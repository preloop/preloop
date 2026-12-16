"""Repository-scoped console reads and verified changes with offline providers."""

import hashlib
import hmac
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from preloop.api.endpoints import issue_compliance, issues, webhooks
from preloop.api.endpoints import issue_dependencies as links
from preloop.api.endpoints import issue_duplicates as pairs
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.issue import issue_text_unchanged, issue_work
from preloop.models.crud.tracker import scope_summary, tracker_work
from preloop.models.crud.tracker_hook_receipt import (
    record_subscription,
    record_task_delivery,
)
from preloop.services.tracker_hooks import GITHUB_EVENTS, reconcile_project
from preloop.sync.exceptions import TrackerResponseError
from sqlalchemy.orm import Session


@pytest.fixture
def scope(
    db_session: Session, test_user: models.User, test_tracker: models.Tracker
) -> SimpleNamespace:
    """Create one allowed and one excluded repository under the same owner."""

    def create(model: Any, **values: Any) -> Any:
        return CRUDBase(model).create(db_session, obj_in=values)

    tracker = test_tracker
    org = create(
        models.Organization, name="Example", tracker_id=tracker.id, identifier="example"
    )
    secret = crud.crud_organization.ensure_webhook_secret(
        db_session, organization_id=org.id
    )
    for level, kind, key in [
        ("ORGANIZATION", "INCLUDE", "example"),
        ("PROJECT", "EXCLUDE", "42"),
    ]:
        create(
            models.TrackerScopeRule,
            tracker_id=tracker.id,
            scope_type=level,
            rule_type=kind,
            identifier=key,
        )
    allowed, hidden = [
        create(
            models.Project,
            name=name,
            slug="example/" + name,
            identifier=str(number),
            organization_id=org.id,
        )
        for name, number in [("api", 41), ("hidden", 42)]
    ]
    first, second, third, private = [
        create(
            models.Issue,
            key=f"#{i}",
            title=f"Report {i}",
            description="Example",
            external_id=str(i + 100),
            tracker_id=tracker.id,
            project_id=project.id,
        )
        for i, project in enumerate([allowed, allowed, allowed, hidden], 1)
    ]
    model = create(
        models.AIModel,
        name="Fixture",
        provider_name="example",
        model_identifier="offline",
        account_id=test_user.account_id,
    )
    pair, _ = [
        create(
            models.IssueDuplicate,
            issue1_id=first.id,
            issue2_id=item.id,
            ai_model_id=model.id,
            decision="duplicate",
        )
        for item in [second, private]
    ]
    return SimpleNamespace(
        db=db_session,
        user=test_user,
        tracker=tracker,
        project=allowed,
        first=first,
        second=second,
        third=third,
        private=private,
        org=org,
        secret=secret,
        pair=pair,
        create=create,
    )


def inventory(scope: SimpleNamespace, **kwargs: Any) -> dict[str, Any]:
    """Read a project page with the same scope as its count."""
    filters = dict(
        projects=True,
        tracker_id=scope.tracker.id,
        search="",
        state="",
        since=None,
        count=False,
        cursor=0,
        limit=50,
        sort="name",
    )
    return tracker_work(scope.db, scope.user.account_id, **(filters | kwargs))


def test_scoped_counts_and_membership(scope: SimpleNamespace) -> None:
    """An inaccessible pair, issue or tracker cannot leak through totals."""
    assert inventory(scope, count=True) == {"total": 1, "matched": 1}
    assert inventory(scope, search="hidden", count=True) == {"total": 1, "matched": 0}
    assert inventory(scope)["items"][0].open_issues == 3
    assert scope_summary(scope.db, scope.user.account_id, scope.tracker.id) == {
        "organization_include": 1,
        "project_exclude": 1,
    }
    assert not scope_summary(scope.db, uuid4(), scope.tracker.id)
    for kind, count in (("similar", 1), ("issues", 3), ("compliance", 3)):
        args = dict(
            kind=kind,
            tracker_id=None,
            project_id="",
            search="",
            state="",
            prompt="fixture",
            score=0,
            cursor=0,
            limit=1,
            sort="name",
        )
        assert issue_work(scope.db, scope.user.account_id, count=True, **args) == {
            "matched": count,
            "total": count,
        }
        page = issue_work(scope.db, scope.user.account_id, count=False, **args)
        assert len(page["items"]) == 1
        assert page["nextCursor"] == ("1" if count > 1 else None)
    for tracker, issue in [(uuid4(), scope.first), (scope.tracker.id, scope.private)]:
        with pytest.raises(HTTPException) as exc:
            issues.issue_detail(tracker, issue.id, scope.db, scope.user)
        assert exc.value.status_code == 404


def test_read_and_managed_authorization_are_distinct(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the saved grant separate from validation and delivery evidence."""
    from unittest.mock import Mock

    from preloop.api.endpoints import trackers

    crud.crud_tracker.update(
        scope.db,
        db_obj=scope.tracker,
        obj_in={
            "auth_type": "managed_oauth",
            "tracker_type": "bitbucket",
            "connection_details": {"workspace": "example"},
            "is_valid": True,
        },
    )
    grants = Mock(return_value={scope.tracker.id: "invalidated"})
    monkeypatch.setattr(trackers.crud_managed_oauth, "grant_statuses", grants)
    monkeypatch.setattr(
        trackers,
        "get_plugin_manager",
        lambda: SimpleNamespace(
            get_enabled_features=lambda: {"features": {"bitbucket_cloud_oauth": True}}
        ),
    )
    page = trackers.tracker_inventory(
        db=scope.db, current_user=scope.user, cursor=0, limit=50, sort="validation"
    )
    item = next(i for i in page["items"] if i["id"] == scope.tracker.id)
    assert item["authorization_state"] == "reconnect_required"
    assert item["is_valid"] and item["created_at"] and item["state"] == "pending"
    assert not (
        {"connection_details", "managed_bound", "managed_disconnected"} & item.keys()
    )
    grants.assert_called_once_with(
        scope.db, account_id=scope.user.account_id, tracker_ids=[scope.tracker.id]
    )


@pytest.mark.asyncio
async def test_hooks_and_signed_replay(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same signed event cannot advance delivery or register a second hook."""
    monkeypatch.setenv("PRELOOP_URL", "https://example.com")
    url = f"https://example.com/api/v1/private/webhooks/github/{scope.org.id}"
    hook = dict(config={"url": url}, active=True, events=GITHUB_EVENTS, id=17)
    client = AsyncMock()
    client._make_request.side_effect = [[], [hook]]
    client._request.return_value = hook
    for _ in range(2):
        assert await reconcile_project(scope.db, client, scope.project) == "registered"
    client._request.assert_awaited_once()
    assert inventory(scope)["items"][0].delivered_at is None
    raw = b'{"action":"opened","repository":{"id":41,"full_name":"example/api"},"pull_request":{"number":1}}'
    signature = hmac.new(scope.secret.encode(), raw, hashlib.sha256).hexdigest()
    headers = {
        "X-Hub-Signature-256": "sha256=" + signature,
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "example-delivery",
    }
    timestamps = []
    for _ in range(2):
        plan = webhooks._WebhookPlan()
        webhooks._prepare_webhook(
            "github", str(scope.org.id), raw, headers, scope.db, plan
        )
        task = next(
            args for name, _, args in plan.tasks if name == "process_webhook_event"
        )
        record_task_delivery(scope.db, task)
        row = inventory(scope)["items"][0]
        assert (
            row.subscription == "registered"
            and row.delivered_at
            and row.delivery_ref != "example-delivery"
        )
        timestamps.append(row.delivered_at)
    assert timestamps[0] == timestamps[1]
    assert inventory(scope, projects=False)["items"][0].state == "verified"
    record_subscription(scope.db, scope.tracker.id, scope.project.id, "denied")
    current = inventory(scope)["items"][0]
    assert current.state == "denied" and current.delivered_at == timestamps[0]
    assert inventory(scope, projects=False)["items"][0].state == "manual"


@pytest.mark.asyncio
async def test_hook_states(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing callbacks, denied grants and provider hooks are distinct."""
    client = AsyncMock()
    monkeypatch.delenv("PRELOOP_URL", raising=False)
    assert await reconcile_project(scope.db, client, scope.project) == "manual"
    monkeypatch.setenv("PRELOOP_URL", "https://example.com")
    client._make_request.side_effect = TrackerResponseError("denied", status_code=403)
    assert await reconcile_project(scope.db, client, scope.project) == "denied"
    crud.crud_tracker.update(
        scope.db, db_obj=scope.tracker, obj_in={"auth_type": "github_app"}
    )
    assert await reconcile_project(scope.db, client, scope.project) == "provider"
    assert inventory(scope)["items"][0].delivered_at is None


def provider(scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Use a repository-local provider that reads back what it accepted."""
    client = AsyncMock()
    state = {
        item.key: SimpleNamespace(
            title=item.title,
            description=item.description,
            status=SimpleNamespace(name="Open", category="todo"),
        )
        for item in (scope.first, scope.second)
    }

    def update(key: str, data: Any) -> None:
        if data.status:
            state[key].status = SimpleNamespace(name="Closed", category="done")
        else:
            state[key].title = data.title
            state[key].description = data.description

    client.update_issue.side_effect = update
    client.get_issue.side_effect = lambda key: state["#" + key]
    monkeypatch.setattr(issues, "get_tracker_client", AsyncMock(return_value=client))
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "reverse"),
    [
        ("merge", False),
        ("merge", True),
        ("dismiss", False),
        ("close", True),
        ("deconflict", False),
    ],
)
async def test_pair_direction(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, action: str, reverse: bool
) -> None:
    """Bind the survivor to the actual stored pair and verify provider writes."""
    client = provider(scope, monkeypatch)
    first, second = [
        pairs.ReviewedText(
            id=i.id, revision=i.updated_at, title=i.title, description="Reviewed"
        )
        for i in [scope.first, scope.second]
    ]
    keep, other = (
        (scope.second, scope.first) if reverse else (scope.first, scope.second)
    )
    body = pairs.ReviewedResolution(
        pair_id=scope.pair.id,
        first=first,
        second=second,
        action=action,
        survivor=keep.id,
    )
    result = await pairs.resolve_reviewed_pair(body, scope.db, scope.user)
    if action == "dismiss":
        client.update_issue.assert_not_awaited()
        assert scope.pair.resolution == "not_a_duplicate"
    elif action == "deconflict":
        assert scope.first.description == scope.second.description == "Reviewed"
    else:
        assert result["survivor"] == keep.key
        assert result["statuses"][other.key] == "closed"
        assert keep.status == "open" and other.status == "closed"
    with pytest.raises(HTTPException):
        await pairs.resolve_reviewed_pair(body, scope.db, scope.user)


@pytest.mark.asyncio
async def test_declined_and_stale_changes(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignore a delayed result and never claim an unconfirmed update."""
    client = provider(scope, monkeypatch)
    issue = scope.first
    assert not issue_text_unchanged(scope.db, issue, (issue.title, "Earlier text"))
    body = issue_compliance.ReviewedWording(
        revision=issue.updated_at - timedelta(seconds=1),
        title="Improved",
        description="Example",
    )
    with pytest.raises(HTTPException) as exc:
        await issue_compliance.apply_wording(issue.id, body, scope.db, scope.user)
    assert exc.value.status_code == 409
    client.update_issue.assert_not_awaited()
    body.revision = issue.updated_at
    client.update_issue.side_effect = None
    with pytest.raises(HTTPException) as exc:
        await issue_compliance.apply_wording(issue.id, body, scope.db, scope.user)
    assert exc.value.status_code == 409 and issue.title != "Improved"


@pytest.mark.asyncio
async def test_directed_links(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Require the target, reject a reverse edge and retry only missing writes."""
    first, second, third = scope.first, scope.second, scope.third

    def suggestion(source: models.Issue, target: models.Issue) -> links.ReviewedLink:
        scope.create(
            models.IssueRelationship,
            source_issue_id=source.id,
            target_issue_id=target.id,
            type="depends_on",
            is_committed=False,
            comes_from_tracker=False,
        )
        return links.ReviewedLink(
            source=source.id,
            target=target.id,
            source_revision=source.updated_at,
            target_revision=target.updated_at,
        )

    client = AsyncMock()
    monkeypatch.setattr(links, "get_tracker_client", AsyncMock(return_value=client))
    a, b, c = (
        suggestion(first, second),
        suggestion(second, third),
        suggestion(third, first),
    )
    for target in [first.id, uuid4(), scope.private.id]:
        with pytest.raises(HTTPException):
            await links.verify_link(
                scope.db, scope.user, a.model_copy(update={"target": target})
            )
    client._make_request.side_effect = [
        [{"id": first.external_id}],
        [],
        [],
        [{"id": second.external_id}],
        [],
        [],
        [],
        [],
        [{"id": third.external_id}],
    ]
    with pytest.raises(HTTPException):
        await links.verify_link(scope.db, scope.user, a)
    client._request.assert_not_awaited()
    assert await links.verify_link(scope.db, scope.user, a) == "confirmed"
    assert await links.verify_link(scope.db, scope.user, a) == "confirmed"
    client._request.assert_awaited_once_with(
        "POST",
        "repos/example/api/issues/2/dependencies/blocked_by",
        {"issue_id": int(first.external_id)},
    )
    client._make_request.assert_awaited_with(
        "repos/example/api/issues/1/dependencies/blocking"
    )
    with pytest.raises(HTTPException):
        await links.verify_link(scope.db, scope.user, b)
    assert await links.verify_link(scope.db, scope.user, b) == "confirmed"
    with pytest.raises(HTTPException) as exc:
        await links.verify_link(scope.db, scope.user, c)
    assert "cycle" in exc.value.detail
    assert client._request.await_count == 2


def test_stored_and_unchecked_neighbors(scope: SimpleNamespace) -> None:
    """Offer one comparison for each visible pair even before a model verdict."""
    model = scope.create(
        models.EmbeddingModel,
        name="example-" + str(uuid4()),
        provider="offline",
        version="1",
        dimensions=1536,
    )
    for issue in [scope.first, scope.second, scope.third, scope.private]:
        scope.create(
            models.IssueEmbedding,
            issue_id=issue.id,
            embedding_model_id=model.id,
            embedding=[1.0] + [0.0] * 1535,
        )
    options = dict(
        kind="similar",
        tracker_id=None,
        project_id=str(scope.project.id),
        search="",
        state="",
        prompt="",
        score=0.5,
        cursor=0,
        limit=50,
        sort="name",
    )
    results = issue_work(scope.db, scope.user.account_id, count=False, **options)
    assert len(results["items"]) == 3
    assert sum(row.pair_id is None for row in results["items"]) == 2
    assert all(row.score == 1 for row in results["items"])
    assert (
        issue_work(scope.db, scope.user.account_id, count=True, **options)["matched"]
        == 3
    )


def test_impact_and_analysis_scope(scope: SimpleNamespace) -> None:
    """Return only impacted flow names and reject a hidden second model input."""
    from preloop.models.crud.tracker import tracker_context

    flow = scope.create(
        models.Flow,
        name="Review",
        account_id=scope.user.account_id,
        prompt_template="Fixture",
        agent_config={},
        trigger_event_source=str(scope.tracker.id),
    )
    scope.create(
        models.Flow,
        name="Unrelated",
        account_id=scope.user.account_id,
        prompt_template="Fixture",
        agent_config={},
        trigger_event_source=str(uuid4()),
    )
    result = tracker_context(scope.db, scope.user.account_id, scope.tracker.id)
    assert result["flows"] == [{"name": "Review", "id": flow.id}]
    issues.require_check_scope(
        scope.db, scope.user, [str(scope.first.id), str(scope.second.id)]
    )
    with pytest.raises(HTTPException) as exc:
        issues.require_check_scope(
            scope.db, scope.user, [str(scope.first.id), str(scope.private.id)]
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_installation_bound_to_account(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never list an installation from another account, even with the same name."""
    from preloop.api.endpoints import trackers
    from preloop.sync.trackers.github import GitHubTracker
    from unittest.mock import Mock

    monkeypatch.setattr(trackers, "_limit_connection_tests", AsyncMock())
    lookup = Mock(
        side_effect=[
            None,
            SimpleNamespace(is_suspended=True),
            SimpleNamespace(
                is_suspended=False,
                target_id=15,
                external_id=91,
                permissions={"pull_requests": "read"},
            ),
        ]
    )
    monkeypatch.setattr(
        trackers.crud_oauth_app_installation, "get_by_provider_and_external_id", lookup
    )
    listing = AsyncMock(return_value=[{"id": "41", "name": "API"}])
    monkeypatch.setattr(GitHubTracker, "get_projects", listing)
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            await trackers.installation_projects(91, scope.db, scope.user)
        assert exc.value.status_code == 404
    listing.assert_not_called()
    projects = await trackers.installation_projects(91, scope.db, scope.user)
    lookup.assert_called_with(
        scope.db, provider="github", external_id=91, account_id=scope.user.account_id
    )
    listing.assert_awaited_once_with("15")
    assert projects[0].readable and projects[0].can_post_review is False
    assert projects[0].can_register_hook is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["gitlab", "bitbucket", "azure_devops", "bitbucket_dc"]
)
async def test_selected_repository_only(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Each provider receives the selected repository and cannot receive the hidden one."""
    from unittest.mock import Mock
    from preloop.api.endpoints import (
        trackers,
        azure_devops_webhooks,
        bitbucket_dc_webhooks,
    )

    monkeypatch.setenv("PRELOOP_URL", "https://example.com")
    crud.crud_tracker.update(
        scope.db, db_obj=scope.tracker, obj_in={"tracker_type": kind}
    )
    client = AsyncMock()
    monkeypatch.setattr(trackers, "get_tracker_client", AsyncMock(return_value=client))
    azure = Mock()
    dc = Mock()
    monkeypatch.setattr(azure_devops_webhooks, "register_azure_devops_webhook", azure)
    monkeypatch.setattr(bitbucket_dc_webhooks, "register_bitbucket_dc_webhook", dc)
    with pytest.raises(HTTPException) as exc:
        await trackers.check_project_hook(
            scope.tracker.id, scope.private.project_id, scope.db, scope.user
        )
    assert exc.value.status_code == 404
    result = await trackers.check_project_hook(
        scope.tracker.id, scope.project.id, scope.db, scope.user
    )
    assert result == {"subscription": "registered"}
    if kind in {"azure_devops", "bitbucket_dc"}:
        register = azure if kind == "azure_devops" else dc
        register.assert_called_once()
        assert register.call_args.kwargs["body"].repository == scope.project.slug
    else:
        call = (
            client.register_project_webhook
            if kind == "gitlab"
            else client.register_webhook
        )
        call.assert_awaited_once()
        assert call.call_args.kwargs["project"].id == scope.project.id
