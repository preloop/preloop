"""GitLab webhook registration through the scanner and explicit project check."""

import datetime
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from gitlab.exceptions import GitlabCreateError, GitlabGetError, GitlabListError

from preloop.services.tracker_hooks import reconcile_project
from preloop.sync.scanner.core import TrackerClient, _process_organization
from preloop.sync.trackers.gitlab import GitLabTracker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "errors", "fallback"),
    [
        ("missing_group", 1, False),
        ("unsupported_create", 0, True),
        ("forbidden", 1, False),
        ("group_create_failed", 1, False),
        ("existing", 0, False),
        ("created", 0, False),
        ("existing_project", 0, True),
        ("unsupported", 0, True),
        ("project_create_failed", 1, True),
    ],
)
async def test_gitlab_hook_scan(
    scenario: str,
    errors: int,
    fallback: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only unsupported group hooks allow a scoped project fallback."""
    monkeypatch.setenv("PRELOOP_URL", "https://example.com")
    db = MagicMock()
    client = AsyncMock(spec=TrackerClient)
    client.tracker_type = "gitlab"
    client.tracker = MagicMock(meta_data={}, tracker_type="gitlab", auth_type="pat")
    org = MagicMock(
        id=1, identifier="10", tracker=client.tracker, webhook_secret="test"
    )
    selected = MagicMock(id=2, identifier="20", organization=org)
    client.scan_projects.return_value = [selected]
    client.scan_issues.return_value = ([], 0)
    with patch("preloop.sync.trackers.gitlab.gitlab.Gitlab") as sdk:
        client.client = GitLabTracker("tracker", "test", {})
    gl = sdk.return_value
    group = gl.groups.get.return_value.hooks
    project = gl.projects.get.return_value.hooks
    group.list.return_value = []
    project.list.return_value = []
    if scenario == "missing_group":
        gl.groups.get.side_effect = GitlabGetError(
            "private response", response_code=404
        )
    elif scenario == "unsupported_create":
        group.create.side_effect = GitlabCreateError(
            "private response", response_code=404
        )
    elif fallback or scenario == "forbidden":
        group.list.side_effect = GitlabListError(
            "private response", response_code=404 if fallback else 403
        )
    elif scenario == "existing":
        group.list.return_value = [
            MagicMock(url="https://example.com/api/v1/private/webhooks/gitlab/1")
        ]
    elif scenario == "group_create_failed":
        group.create.side_effect = GitlabCreateError(
            "private response 404 409 ", response_code=500
        )
    if scenario == "existing_project":
        project.list.return_value = [
            MagicMock(
                url="https://example.com/api/v1/private/webhooks/gitlab/1",
                push_events=False,
            )
        ]
    if scenario == "project_create_failed":
        project.create.side_effect = GitlabCreateError(
            "private response 404 409 ", response_code=500
        )

    with (
        patch("preloop.models.crud.crud_tracker.update") as update,
        patch("preloop.sync.scanner.core.crud_organization.update"),
        patch("preloop.sync.trackers.gitlab.crud_webhook.create"),
        patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
    ):
        stats = await _process_organization(
            db, client, org, datetime.datetime.now(datetime.UTC), False
        )
        assert stats["errors"] == stats["organizations"]["errors"] == errors
        client.scan_issues.assert_awaited_once()
        gl.groups.get.assert_called_once_with("10")
        assert group.list.call_count == int(scenario != "missing_group")
        assert group.create.call_count == int(
            scenario in {"created", "group_create_failed", "unsupported_create"}
        )
        assert update.call_count == int(fallback)
        assert gl.projects.get.call_args_list == ([call("20")] if fallback else [])
        assert project.list.call_count == int(fallback)
        assert project.create.call_count == int(
            fallback and scenario != "existing_project"
        )
        project.update.assert_not_called()
        sleep.assert_not_awaited()
        assert "private response" not in caplog.text
        if scenario == "forbidden":
            assert "HTTP 403" in caplog.text
        if errors and not fallback:
            assert "Owner" in caplog.text
        if scenario == "project_create_failed":
            assert "Maintainer" in caplog.text
            assert "Check hooks" in caplog.text
            project.create.side_effect = None
            with patch("preloop.services.tracker_hooks.record_subscription") as record:
                assert (
                    await reconcile_project(db, client.client, selected) == "registered"
                )
                record.assert_called_once_with(
                    db, client.tracker.id, selected.id, "registered"
                )
            assert gl.projects.get.call_args_list == [call("20"), call("20")]
            assert project.create.call_count == 2
            group.list.assert_called_once()
