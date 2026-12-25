"""Explicit reconnects must discover projects without stealing tracker scope."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_organization
from preloop.sync import tasks
from preloop.sync.scanner.core import TrackerClient


@pytest.mark.asyncio
async def test_on_demand_defaults_to_forced_discovery() -> None:
    with patch.object(tasks, "poll_tracker", AsyncMock(return_value={})) as poll:
        await tasks.poll_tracker_on_demand("tracker-id")
    poll.assert_awaited_once_with("tracker-id", None, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("same_account", [True, False])
@pytest.mark.parametrize("tracker_type", ["bitbucket", "jira"])
@pytest.mark.parametrize("old_deleted", [True, False])
async def test_reconnect_does_not_reparent_recent_organization(
    db_session: Session,
    test_user: models.User,
    same_account: bool,
    tracker_type: str,
    old_deleted: bool,
) -> None:
    old_account_id = test_user.account_id
    if not same_account:
        old_account_id = crud_account.create(
            db_session, obj_in={"organization_name": f"Other {uuid4().hex}"}
        ).id
    old = models.Tracker(
        name="Original",
        is_deleted=old_deleted,
        tracker_type=tracker_type,
        account_id=old_account_id,
        url="https://tracker.example.com",
    )
    new = models.Tracker(
        name="Reconnect",
        tracker_type=tracker_type,
        account_id=test_user.account_id,
        url="https://tracker.example.com",
    )
    db_session.add_all([old, new])
    db_session.flush()
    recent = datetime.now(timezone.utc)
    original = models.Organization(
        name="Workspace",
        identifier="shared-workspace",
        tracker_id=old.id,
        last_polling_update=recent,
    )
    db_session.add_all(
        [
            original,
            models.TrackerScopeRule(
                tracker_id=new.id,
                scope_type="ORGANIZATION",
                rule_type="INCLUDE",
                identifier="shared-workspace",
            ),
        ]
    )
    db_session.flush()
    client = TrackerClient(new, initialize_client=False)
    client.client = MagicMock()
    client.client.get_organizations = AsyncMock(
        return_value=[{"id": "shared-workspace", "name": "Workspace"}]
    )
    client.client.transform_organization.return_value = {
        "identifier": "shared-workspace",
        "name": "Workspace",
    }
    found = await client.scan_organizations(db_session)
    assert len(found) == 1
    assert found[0].id != original.id
    assert found[0].tracker_id == new.id
    assert found[0].last_polling_update is None
    db_session.refresh(original)
    assert original.tracker_id == old.id
    assert original.last_polling_update == recent
    if old_deleted:
        resolved = crud_organization.get_by_identifier(
            db_session,
            identifier="shared-workspace",
            account_id=str(test_user.account_id),
        )
        assert resolved is not None
        assert resolved.id == found[0].id


@pytest.mark.asyncio
@pytest.mark.parametrize("on_demand", [True, False])
async def test_explicit_sync_bypasses_recent_poll_but_scheduled_poll_does_not(
    on_demand: bool,
) -> None:
    from preloop.sync.scanner import core

    db = MagicMock(spec=Session)
    tracker = models.Tracker(
        id=uuid4(), name="Tracker", tracker_type="bitbucket", is_deleted=False
    )
    organization = models.Organization(
        name="Workspace",
        identifier="workspace",
        tracker_id=tracker.id,
        last_polling_update=datetime.now(timezone.utc),
    )
    scanner = MagicMock()
    scanner.scan_organizations = AsyncMock(return_value=[organization])
    process = AsyncMock(return_value={"projects": 1})
    with (
        patch.object(tasks, "get_db_session", lambda: iter([db])),
        patch.object(tasks.crud_tracker, "get", return_value=tracker),
        patch.object(tasks.crud_tracker, "validate"),
        patch.object(core, "TrackerClient", return_value=scanner),
        patch.object(core, "_process_organization", process),
    ):
        function = tasks.poll_tracker_on_demand if on_demand else tasks.poll_tracker
        stats = await function(str(tracker.id))
    assert stats is not None
    assert stats["projects"] == (1 if on_demand else 0)
    assert stats["organizations"]["skipped_polling"] == (0 if on_demand else 1)
    assert process.await_count == (1 if on_demand else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["empty", "organization", "project", "both"])
async def test_cleanup_handles_sparse_scopes_and_preserves_other_tracker_webhooks(
    db_session: Session, test_user: models.User, scope: str
) -> None:
    from preloop.models.crud import crud_webhook

    other_account = crud_account.create(
        db_session, obj_in={"organization_name": f"Other {uuid4().hex}"}
    )
    target = models.Tracker(
        name="Deleted",
        tracker_type="bitbucket",
        is_deleted=True,
        account_id=test_user.account_id,
        url="https://example.com",
    )
    other = models.Tracker(
        name="Other",
        tracker_type="bitbucket",
        is_deleted=False,
        account_id=other_account.id,
        url="https://example.com",
    )
    db_session.add_all([target, other])
    db_session.flush()
    other_org = models.Organization(
        name="Other", identifier="workspace", tracker_id=other.id
    )
    db_session.add(other_org)
    db_session.flush()
    other_project = models.Project(
        name="Other", identifier="repo", organization_id=other_org.id
    )
    db_session.add(other_project)
    db_session.flush()
    other_hook = models.Webhook(
        external_id="other-hook",
        url="https://example.com/hook",
        secret="test",
        events=[],
        project_id=other_project.id,
    )
    orphan = models.Webhook(
        external_id="unassigned",
        url="https://example.com/hook",
        secret="test",
        events=[],
    )
    db_session.add_all([other_hook, orphan])
    owned_hook = None
    mixed_hook = None
    if scope != "empty":
        org = models.Organization(
            name="Target", identifier="workspace", tracker_id=target.id
        )
        db_session.add(org)
        db_session.flush()
        project = None
        if scope in {"project", "both"}:
            project = models.Project(
                name="Target", identifier="repo", organization_id=org.id
            )
            db_session.add(project)
            db_session.flush()
        owned_hook = models.Webhook(
            external_id="owned-hook",
            url="https://example.com/hook",
            secret="test",
            events=[],
            organization_id=org.id if scope in {"organization", "both"} else None,
            project_id=project.id if project else None,
        )
        mixed_hook = models.Webhook(
            external_id="mixed-hook",
            url="https://example.com/hook",
            secret="test",
            events=[],
            organization_id=org.id,
            project_id=other_project.id,
        )
        db_session.add_all([owned_hook, mixed_hook])
    db_session.flush()
    owned_id = owned_hook.id if owned_hook else None
    preserved_ids = [other_hook.id, orphan.id] + ([mixed_hook.id] if mixed_hook else [])
    assert len(crud_webhook.get_for_tracker(db_session, tracker_id=str(target.id))) == (
        0 if scope == "empty" else 1
    )
    client = MagicMock(unregister_webhook=AsyncMock(return_value=True))
    with (
        patch.object(tasks, "get_db_session", lambda: iter([db_session])),
        patch.object(db_session, "close"),
        patch(
            "preloop.sync.trackers.create_tracker_client",
            AsyncMock(return_value=client),
        ),
    ):
        await tasks.cleanup_tracker_webhooks(str(target.id))
    removed = [call.kwargs["webhook"] for call in client.unregister_webhook.mock_calls]
    assert removed == ([owned_hook] if owned_hook else [])
    db_session.expire_all()
    if owned_id:
        assert db_session.get(models.Webhook, owned_id) is None
    for identifier in preserved_ids:
        assert db_session.get(models.Webhook, identifier) is not None


@pytest.mark.asyncio
async def test_cleanup_reports_skipped_ownership_recheck(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = models.Tracker(
        id=uuid4(),
        name="Deleted",
        tracker_type="bitbucket",
        url="https://example.com",
        is_deleted=True,
    )
    webhook = models.Webhook(
        id=uuid4(), external_id="hook", url="https://example.com/hook"
    )
    db = MagicMock(spec=Session)
    with (
        patch.object(tasks, "get_db_session", lambda: iter([db])),
        patch.object(tasks.crud_tracker, "get_by_id", return_value=tracker),
        patch.object(tasks.crud_webhook, "is_shared", return_value=True),
        patch.object(tasks.crud_webhook, "get_for_tracker", return_value=[webhook]),
        patch.object(tasks.crud_webhook, "remove_for_tracker", return_value=0),
        caplog.at_level("INFO", logger=tasks.logger.name),
    ):
        await tasks.cleanup_tracker_webhooks(str(tracker.id))
    assert "no longer belongs to tracker" in caplog.text
    assert "0 of 0 left at the provider" in caplog.text


def _disconnected_bitbucket(
    db_session: Session, test_user: models.User
) -> tuple[models.Tracker, models.Webhook]:
    """A disconnected tracker beside someone else's live one on the same URL."""
    other_account = crud_account.create(
        db_session, obj_in={"organization_name": f"Other {uuid4().hex}"}
    )
    tracker, neighbour = (
        models.Tracker(
            name=name,
            tracker_type="bitbucket",
            is_deleted=deleted,
            account_id=account,
            url="https://api.bitbucket.org/2.0",
            api_key="synthetic",
        )
        for name, deleted, account in (
            ("Example code", True, test_user.account_id),
            ("Neighbour", False, other_account.id),
        )
    )
    db_session.add_all([tracker, neighbour])
    db_session.flush()
    org = models.Organization(
        name="Example", identifier="example", tracker_id=tracker.id
    )
    db_session.add(org)
    db_session.flush()
    project = models.Project(
        name="demo",
        identifier="example/demo",
        slug="example/demo",
        organization_id=org.id,
    )
    db_session.add(project)
    db_session.flush()
    hook = models.Webhook(
        external_id="{hook-1}",
        url=f"https://preloop.example.com/private/webhooks/bitbucket/{org.id}",
        secret="test",
        events=[],
        project_id=project.id,
    )
    db_session.add(hook)
    db_session.flush()
    return tracker, hook


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_answers", [True, False])
async def test_disconnecting_removes_the_hook_at_the_provider_or_says_so(
    db_session: Session, test_user: models.User, provider_answers: bool
) -> None:
    """The real client is used: it once refused the arguments it was given."""
    from preloop.sync.exceptions import TrackerResponseError
    from preloop.sync.trackers.bitbucket import BitbucketTracker

    tracker, hook = _disconnected_bitbucket(db_session, test_user)
    hook_id = hook.id
    client = BitbucketTracker(str(tracker.id), "synthetic", {"url": tracker.url})
    request = AsyncMock(
        side_effect=None if provider_answers else TrackerResponseError("HTTP 403")
    )
    with (
        patch.object(tasks, "get_db_session", lambda: iter([db_session])),
        patch.object(db_session, "close"),
        patch.object(client, "_request", request),
        patch(
            "preloop.sync.trackers.create_tracker_client",
            AsyncMock(return_value=client),
        ),
    ):
        await tasks.cleanup_tracker_webhooks(str(tracker.id))

    method, path = request.await_args.args
    assert method == "DELETE"
    assert path.endswith("example/demo/hooks/%7Bhook-1%7D")
    db_session.expire_all()
    assert db_session.get(models.Webhook, hook_id) is None
    events = (
        db_session.query(models.AuditLog)
        .filter(
            models.AuditLog.account_id == test_user.account_id,
            models.AuditLog.status == "failure",
        )
        .all()
    )
    if provider_answers:
        assert events == []
        return
    assert [event.details["action"] for event in events] == [
        "webhooks_left_at_provider"
    ]
    assert events[0].details["new_value"]["webhooks"] == [
        {"id": "{hook-1}", "project": "demo"}
    ]
