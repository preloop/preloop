"""Repository-scoped console reads and verified changes with offline providers."""

import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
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
from sqlalchemy.engine import Engine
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
    result = await run_in_threadpool(
        pairs.resolve_reviewed_pair, body, scope.db, scope.user
    )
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
        await run_in_threadpool(pairs.resolve_reviewed_pair, body, scope.db, scope.user)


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
        await run_in_threadpool(
            issue_compliance.apply_wording, issue.id, body, scope.db, scope.user
        )
    assert exc.value.status_code == 409
    client.update_issue.assert_not_awaited()
    body.revision = issue.updated_at
    client.update_issue.side_effect = None
    with pytest.raises(HTTPException) as exc:
        await run_in_threadpool(
            issue_compliance.apply_wording, issue.id, body, scope.db, scope.user
        )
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
            await run_in_threadpool(
                trackers.installation_projects, 91, scope.db, scope.user
            )
        assert exc.value.status_code == 404
    listing.assert_not_called()
    projects = await run_in_threadpool(
        trackers.installation_projects, 91, scope.db, scope.user
    )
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
        await run_in_threadpool(
            trackers.check_project_hook,
            scope.tracker.id,
            scope.private.project_id,
            scope.db,
            scope.user,
        )
    assert exc.value.status_code == 404
    result = await run_in_threadpool(
        trackers.check_project_hook,
        scope.tracker.id,
        scope.project.id,
        scope.db,
        scope.user,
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


def test_draft_checks_saved_and_proposed_without_writing(
    scope: SimpleNamespace, client: Any
) -> None:
    """Compare only submitted identities against the live tracker rules."""
    path = "/api/v1/work/trackers/preview"
    body: dict[str, Any] = {
        "provider": "github",
        "tracker_id": str(scope.tracker.id),
        "rules": [
            {
                "scope_type": "ORGANIZATION",
                "rule_type": "INCLUDE",
                "identifier": "example",
            },
            {"scope_type": "PROJECT", "rule_type": "INCLUDE", "identifier": "43"},
        ],
        "samples": [
            {"organization": "example", "identifier": "43"},
            {"organization": "example", "identifier": "41"},
        ],
    }
    result = client.post(path, json=body)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["samples"] == [
        {"saved": True, "proposed": True},
        {"saved": True, "proposed": False},
    ]
    assert "hidden" not in result.text
    assert "test_key" not in result.text
    assert not scope.db.dirty
    assert (
        len(
            crud.crud_tracker_scope_rule.get_by_tracker(
                scope.db, tracker_id=scope.tracker.id
            )
        )
        == 2
    )
    assert (
        client.post(path, json={**body, "tracker_id": str(uuid4())}).status_code == 404
    )
    assert client.post(path, json={**body, "provider": "jira"}).status_code == 404
    assert client.post(path, json={**body, "api_key": "ignored"}).status_code == 422
    body["rules"][1]["rule_type"] = "EXCLUDE"
    data = client.post(path, json=body).json()
    assert data["samples"][0] == {"saved": True, "proposed": False}
    assert data["samples"][1] == {"saved": True, "proposed": True}


def test_preset_preview_uses_execution_scope_and_checks_every_target(
    scope: SimpleNamespace, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check a future clone, the real execution owner and a changed tool grant."""
    from preloop.flow_presets import PRESET_SLUGS
    from preloop.services import policy_evaluator
    from preloop.services.preset_runner import TRIAGE_SLUG

    account = crud.crud_account.get(scope.db, id=scope.user.account_id)
    assert account is not None
    owner = crud.crud_user.create(
        scope.db,
        obj_in={
            "account_id": account.id,
            "email": "owner@example.com",
            "username": "runtime",
            "hashed_password": "unused",
            "is_active": True,
        },
    )
    crud.crud_account.update(
        scope.db, db_obj=account, obj_in={"primary_user_id": owner.id}
    )
    monkeypatch.setattr(crud.tool_sets, "can_manage", lambda *_: True)
    calls = []
    evaluate = policy_evaluator.evaluate_policy

    def observe(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return evaluate(*args, **kwargs)

    monkeypatch.setattr(policy_evaluator, "evaluate_policy", observe)
    # Resolve this test's preset even when the global catalogue is seeded.
    monkeypatch.setitem(PRESET_SLUGS, TRIAGE_SLUG, f"Triage preset {uuid4()}")
    preset = scope.create(
        models.Flow,
        name=PRESET_SLUGS[TRIAGE_SLUG],
        is_preset=True,
        prompt_template="Example",
        agent_config={},
        allowed_mcp_tools=[{"name": "get_issue"}],
    )
    path = "/api/v1/work/trackers/preset-preview"
    target = {
        "kind": "issue",
        "issue_id": str(scope.first.id),
        "tracker_id": str(scope.tracker.id),
    }
    body = {"preset_slug": TRIAGE_SLUG, "target": target}
    result = client.post(path, json=body)
    assert result.status_code == 200, result.text
    preview = result.json()
    assert preview["mode"] == "create"
    assert preview["flow_id"] is None
    assert preview["samples"][1]["outcome"] == "blocked"
    assert all(c["record"] is False and c["user_id"] == owner.id for c in calls)
    assert calls[0]["subject_context"]["runtime_principal_type"] == "flow_execution"
    assert calls[0]["subject_context"]["flow_id"] is None
    assert (
        crud.crud_flow.get_by_source_preset(
            scope.db, account_id=account.id, source_preset_id=preset.id
        )
        is None
    )
    flow = scope.create(
        models.Flow,
        name="Triage",
        source_preset_id=preset.id,
        account_id=account.id,
        prompt_template="Example",
        agent_config={},
        allowed_mcp_tools=[{"tool_name": "get_issue"}, "add_comment"],
    )
    saved = client.post(path, json=body).json()
    assert saved["mode"] == "run"
    assert saved["flow_id"] == str(flow.id)
    assert calls[-1]["subject_context"]["flow_id"] == str(flow.id)
    assert saved["samples"][1]["outcome"] != "blocked"
    CRUDBase(models.Flow).update(
        scope.db, db_obj=flow, obj_in={"allowed_mcp_tools": []}
    )
    changed = client.post(path, json=body).json()
    assert changed["revision"] != saved["revision"]
    assert all(row["outcome"] == "blocked" for row in changed["samples"])
    for other in ({"tracker_id": str(uuid4())}, {"issue_id": str(scope.private.id)}):
        response = client.post(
            path,
            json={"preset_slug": TRIAGE_SLUG, "targets": [target, {**target, **other}]},
        )
        assert response.status_code == 404
        assert scope.private.title not in response.text
    assert client.post(path, json={**body, "confirm_create": True}).status_code == 422


def test_reconnect_checks_managed_grant_without_resolving_it(
    scope: SimpleNamespace, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing plugin, changed grant and a lost project never borrow old evidence."""
    from preloop.api.endpoints import trackers

    tracker = crud.crud_tracker.update(
        scope.db,
        db_obj=scope.tracker,
        obj_in={
            "auth_type": "managed_oauth",
            "tracker_type": "bitbucket",
            "connection_details": {"workspace": "example"},
            "is_valid": True,
        },
    )
    flags = {"bitbucket_cloud_oauth": False}
    monkeypatch.setattr(
        trackers,
        "get_plugin_manager",
        lambda: SimpleNamespace(get_enabled_features=lambda: {"features": flags}),
    )
    secret = scope.create(
        models.SecretReference,
        account_id=tracker.account_id,
        name="Provider",
        backend_type="local_encrypted",
        secret_kind="oauth_client_secret",
        encrypted_value="synthetic",
    )
    config = scope.create(
        models.OAuthProviderConfiguration,
        account_id=tracker.account_id,
        provider="bitbucket",
        canonical_instance="https://example.com",
        context="workspace",
        client_id="synthetic",
        client_secret_id=secret.id,
        callback_uri="https://example.com/callback",
        selected_permissions=[],
    )
    grant = scope.create(
        models.OAuthToken,
        account_id=tracker.account_id,
        user_id=scope.user.id,
        tracker_id=tracker.id,
        provider="bitbucket",
        auth_mode="managed_oauth",
        status="active",
        configuration_id=config.id,
        configuration_version=config.version,
        provider_subject="synthetic",
        canonical_instance=config.canonical_instance,
        access_token_encrypted="synthetic",
    )
    assert (
        crud.crud_managed_oauth.grant_revision(
            scope.db, account_id=uuid4(), tracker_id=tracker.id
        )
        is None
    )
    monkeypatch.setattr(
        trackers, "create_tracker_client", AsyncMock(side_effect=AssertionError)
    )
    path = "/api/v1/work/trackers/preview"
    body = {
        "provider": "bitbucket",
        "tracker_id": str(tracker.id),
        "preferred": str(scope.project.id),
    }
    offline = client.post(path, json=body).json()
    assert offline["authorization"] == "unavailable"
    assert offline["project"] == scope.project.slug
    flags["bitbucket_cloud_oauth"] = True
    connected = client.post(path, json=body).json()
    assert connected["authorization"] == "connected"
    CRUDBase(models.OAuthToken).update(
        scope.db, db_obj=grant, obj_in={"rotation_version": 2}
    )
    changed = client.post(path, json=body).json()
    assert changed["revision"] != connected["revision"]
    CRUDBase(models.OAuthToken).update(
        scope.db, db_obj=grant, obj_in={"status": "invalidated"}
    )
    lost = client.post(
        path, json={**body, "preferred": str(scope.private.project_id)}
    ).json()
    assert lost["authorization"] == "reconnect_required"
    assert lost["project"] is None and not lost["samples"]


def test_reviewer_uses_flow_rules_and_provider_target(
    scope: SimpleNamespace, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compare the gateway's held decision with a private GitLab review draft."""
    from preloop.flow_presets import PRESET_SLUGS
    from preloop.services.preset_runner import REVIEWER_SLUG
    from preloop.services.subject_governance import set_subject_governance
    from preloop.services import policy_evaluator

    tracker = crud.crud_tracker.update(
        scope.db,
        db_obj=scope.tracker,
        obj_in={"tracker_type": "gitlab", "url": "https://example.com"},
    )
    monkeypatch.setitem(PRESET_SLUGS, REVIEWER_SLUG, f"Review preset {uuid4()}")
    preset = scope.create(
        models.Flow,
        name=PRESET_SLUGS[REVIEWER_SLUG],
        is_preset=True,
        prompt_template="Example",
        agent_config={},
    )
    flow = scope.create(
        models.Flow,
        name="Review",
        source_preset_id=preset.id,
        account_id=scope.user.account_id,
        prompt_template="Example",
        agent_config={},
        allowed_mcp_tools=["get_pull_request", "add_comment"],
    )
    account = crud.crud_account.get(scope.db, id=scope.user.account_id)
    assert account is not None
    meta = set_subject_governance(
        account.meta_data,
        subject_type="flows",
        subject_id=str(flow.id),
        config={
            "tool_enabled_overrides": {"get_pull_request": False},
            "tool_rules": {
                "add_comment": [
                    {"action": "require_approval", "description": "Review comments"}
                ]
            },
        },
    )
    crud.crud_account.update(
        scope.db,
        db_obj=account,
        obj_in={"primary_user_id": scope.user.id, "meta_data": meta},
    )
    request = {
        "preset_slug": REVIEWER_SLUG,
        "target": {
            "kind": "pull_request",
            "project_id": str(scope.project.id),
            "tracker_id": str(tracker.id),
            "number": 7,
        },
    }
    path = "/api/v1/work/trackers/preset-preview"
    evaluate = policy_evaluator.evaluate_policy
    observed = []

    def observe(*args: Any, **kwargs: Any) -> Any:
        observed.append(kwargs)
        return evaluate(*args, **kwargs)

    monkeypatch.setattr(policy_evaluator, "evaluate_policy", observe)
    result = client.post(path, json=request)
    assert result.status_code == 200, result.text
    read, post = result.json()["samples"]
    assert read["outcome"] == "blocked"
    assert post["outcome"] == "approval_required" and post["rule"] == "Review comments"
    assert (
        observed[-1]["tool_args"]["target"]
        == "https://example.com/example/api/-/merge_requests/7"
    )
    assert observed[-1]["record"] is False
    assert evaluate(scope.db, **observed[-1]).action == "require_approval"
    monkeypatch.setattr(crud.tool_sets, "can_manage", lambda *_: False)
    restricted = client.post(path, json=request)
    assert "Review comments" not in restricted.text
    assert all(s["outcome"] == "indeterminate" for s in restricted.json()["samples"])
    CRUDBase(models.Flow).update(
        scope.db,
        db_obj=flow,
        obj_in={"git_clone_config": {"publication_mode": "read_only"}},
    )
    assert client.post(path, json=request).status_code == 409


def test_new_jira_scope_and_tracker_permissions(
    scope: SimpleNamespace, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check a new site's numeric scope and legacy keys without a saved subject."""
    from preloop.services import tracker_preview

    path = "/api/v1/work/trackers/preview"
    body = {
        "provider": "jira",
        "rules": [
            {
                "rule_type": "INCLUDE",
                "scope_type": "ORGANIZATION",
                "identifier": "example.com",
            },
            {"rule_type": "EXCLUDE", "scope_type": "PROJECT", "identifier": "DOCS"},
        ],
        "samples": [
            {"organization": "example.com", "identifier": "41", "slug": "API"},
            {"organization": "example.com", "identifier": "42", "slug": "DOCS"},
            {"organization": "other.example.com", "identifier": "43"},
        ],
    }
    result = client.post(path, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["samples"] == [
        {"saved": None, "proposed": True},
        {"saved": None, "proposed": False},
        {"saved": None, "proposed": False},
    ]
    monkeypatch.setattr(tracker_preview, "has_permission", lambda *_: False)
    assert client.post(path, json=body).status_code == 403
    response = client.post(
        path, json={**body, "provider": "github", "tracker_id": str(scope.tracker.id)}
    )
    assert response.status_code == 403
    assert scope.tracker.name not in response.text


def test_verified_count_matches_visible_repository_states(
    scope: SimpleNamespace,
) -> None:
    """A refused subscription supersedes delivery without erasing its history."""
    from preloop.models.crud.tracker_hook_receipt import record_delivery

    second = scope.create(
        models.Project,
        name="web",
        slug="example/web",
        identifier="43",
        organization_id=scope.org.id,
    )
    for project in (scope.project, second):
        record_delivery(scope.db, scope.tracker, project.identifier, "push", "delivery")
    record_subscription(scope.db, scope.tracker.id, second.id, "denied")
    current = inventory(scope, projects=False)["items"][0]
    assert (current.verified, current.projects, current.state) == (1, 2, "manual")
    assert inventory(scope, state="verified", count=True)["matched"] == 1
    assert inventory(scope, state="denied")["items"][0].delivered_at


@pytest.mark.asyncio
async def test_disconnect_soft_deletes_only_this_tracker(
    scope: SimpleNamespace,
) -> None:
    """The default delete leaves provider cleanup to the queue and keeps local rows."""
    from unittest.mock import patch

    from preloop.api.endpoints import trackers

    tracker_id = scope.tracker.id
    with patch.object(
        trackers.event_bus_service, "publish_task", new_callable=AsyncMock
    ) as publish:
        await trackers.delete_tracker(
            tracker_id=tracker_id, current_user=scope.user, db=scope.db
        )
    publish.assert_awaited_once_with("cleanup_tracker_webhooks", str(tracker_id))
    assert not inventory(scope, projects=False, count=True)["matched"]
    assert scope.tracker.is_deleted and not scope.tracker.is_active
    assert crud.crud_project.get(scope.db, id=scope.project.id)


def hook_preview(scope: SimpleNamespace) -> dict[str, Any]:
    """Get the same uncached pending count and consent scope as the console."""
    from preloop.api.endpoints import trackers

    preview: dict[str, Any] = trackers.tracker_inventory(
        tracker_id=scope.tracker.id,
        projects=True,
        count=True,
        state="pending",
        hook_preview=True,
        db=scope.db,
        current_user=scope.user,
    )
    return preview


def test_check_missing_hooks_leaves_other_hooks_alone(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One pass checks only unconfirmed repositories, once each, in batches."""
    from preloop.api.endpoints import trackers

    receipts = {
        "verified": ("registered", True),
        "registered": ("registered", False),
        "provider": ("provider", False),
        "manual": ("manual", False),
        "denied": ("denied", False),
        "pending": ("pending", False),
    }
    projects = {"api": scope.project}
    for number, name in enumerate([*receipts, *[f"new{i}" for i in range(12)]], 50):
        projects[name] = scope.create(
            models.Project,
            name=name,
            slug="example/" + name,
            identifier=str(number),
            organization_id=scope.org.id,
        )
    for name, (subscription, delivered) in receipts.items():
        record_subscription(scope.db, scope.tracker.id, projects[name].id, subscription)
        if delivered:
            receipt = (
                scope.db.query(models.TrackerHookReceipt)
                .filter_by(project_id=projects[name].id)
                .one()
            )
            receipt.delivered_at = receipt.checked_at
            scope.db.commit()
    missing = {projects[n].id for n in projects if n == "api" or n.startswith("new")}
    missing.add(projects["pending"].id)
    assert len(missing) == 14
    assert {
        row.id for row in inventory(scope, state="pending", limit=50)["items"]
    } == missing
    # Unconfirmed first for the "Open projects" link, verified last.
    order = [row.state for row in inventory(scope, sort="attention")["items"]]
    assert order[:14] == ["pending"] * 14 and order[-1] == "verified"
    assert order[14:16] == ["denied", "manual"]

    calls: list[Any] = []

    def check(db: Session, user: Any, tracker_id: Any, project: Any) -> str:
        calls.append(project.id)
        state = "denied" if project.name == "new3" else "registered"
        if project.name == "new5":
            state = "pending"  # The provider answered, but nothing was confirmed.
        record_subscription(db, tracker_id, project.id, state)
        return state

    monkeypatch.setattr(trackers, "_check_hook", check)
    preview = hook_preview(scope)
    assert preview["matched"] == 14
    body = trackers.MissingHookCheck(continuation=preview["continuation"])
    first = trackers.check_missing_hooks(
        scope.tracker.id, body, db=scope.db, current_user=scope.user
    )
    assert first["checked"] == 10 and first["remaining"] == 4
    assert not first["failed"] and first["continuation"]
    second = trackers.check_missing_hooks(
        scope.tracker.id,
        trackers.MissingHookCheck(continuation=first["continuation"]),
        db=scope.db,
        current_user=scope.user,
    )
    assert second["checked"] == 4 and second["remaining"] == 0
    assert len(calls) == len(set(calls)) == 14 and set(calls) == missing
    outcomes = {**first["outcomes"]}
    for key, value in second["outcomes"].items():
        outcomes[key] = outcomes.get(key, 0) + value
    assert outcomes == {"registered": 12, "denied": 1, "pending": 1}
    states = {
        row.name.removeprefix("example/"): row.state
        for row in inventory(scope, limit=50)["items"]
    }
    assert {name: states[name] for name in receipts} == {
        "verified": "verified",
        "registered": "registered",
        "provider": "provider",
        "manual": "manual",
        "denied": "denied",
        "pending": "registered",
    }
    assert "hidden" not in states


def test_check_missing_hooks_stops_on_provider_failure(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outage reports what was checked and keeps the failed one for later."""
    from preloop.api.endpoints import trackers

    def fail(*_: Any) -> str:
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(trackers, "_check_hook", fail)
    body = trackers.MissingHookCheck(continuation=hook_preview(scope)["continuation"])
    result = trackers.check_missing_hooks(
        scope.tracker.id,
        body,
        db=scope.db,
        current_user=scope.user,
    )
    assert result == {
        "checked": 0,
        "outcomes": {},
        "continuation": None,
        "remaining": 1,
        "failed": True,
    }
    assert inventory(scope)["items"][0].state == "pending"
    with pytest.raises(HTTPException) as replay:
        trackers.check_missing_hooks(
            scope.tracker.id, body, db=scope.db, current_user=scope.user
        )
    assert replay.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        trackers.check_missing_hooks(
            uuid4(), body, db=scope.db, current_user=scope.user
        )
    assert exc.value.status_code == 404


def test_missing_hook_receipt_swap_requires_new_consent(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delivery and a new pending receipt can leave the count unchanged."""
    from unittest.mock import Mock

    from preloop.api.endpoints import trackers
    from preloop.models.crud.tracker_hook_receipt import record_delivery

    second = scope.create(
        models.Project,
        name="web",
        slug="example/web",
        identifier="43",
        organization_id=scope.org.id,
    )
    record_subscription(scope.db, scope.tracker.id, second.id, "registered")
    first = hook_preview(scope)
    assert first["matched"] == 1
    record_delivery(scope.db, scope.tracker, scope.project.identifier, "push", "event")
    record_subscription(scope.db, scope.tracker.id, second.id, "pending")
    fresh = hook_preview(scope)
    assert fresh["matched"] == 1

    check = Mock(return_value="registered")
    monkeypatch.setattr(trackers, "_check_hook", check)
    with pytest.raises(HTTPException) as exc:
        trackers.check_missing_hooks(
            scope.tracker.id,
            trackers.MissingHookCheck(continuation=first["continuation"]),
            db=scope.db,
            current_user=scope.user,
        )
    assert exc.value.status_code == 409
    check.assert_not_called()
    trackers.check_missing_hooks(
        scope.tracker.id,
        trackers.MissingHookCheck(continuation=fresh["continuation"]),
        db=scope.db,
        current_user=scope.user,
    )
    check.assert_called_once()
    assert check.call_args.args[-1].id == second.id


def test_missing_hook_claim_requires_the_original_receipt(
    scope: SimpleNamespace,
) -> None:
    """Only one concurrent claimant can consume a pending revision."""
    from preloop.models.crud.tracker_hook_receipt import (
        claim_missing_hook,
        missing_hook_projects,
    )

    for _ in range(2):
        args = (scope.db, scope.user.account_id, scope.tracker.id)
        (target,) = missing_hook_projects(*args, after=None)
        revision = scope.tracker.last_updated
        project = claim_missing_hook(*args, target, revision)
        assert project and project.slug == "example/api"
        assert claim_missing_hook(*args, target, revision) is None
        row = inventory(scope)["items"][0]
        assert row.state == "pending" and not row.checked_at and not row.delivered_at


def test_changed_second_page_and_lost_response(
    scope: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject an equal-size substitution and never replay an unanswered attempt."""
    from preloop.api.endpoints import trackers

    projects = [scope.project]
    for number in range(50, 62):
        projects.append(
            scope.create(
                models.Project,
                name=f"repo-{number}",
                slug=f"example/repo-{number}",
                identifier=str(number),
                organization_id=scope.org.id,
            )
        )
    ids = sorted(project.id for project in projects)
    tracker = scope.tracker.id
    record_subscription(scope.db, tracker, ids[-1], "registered")
    attempts: list[UUID] = []

    def check(db: Session, user: Any, tracker_id: UUID, project: models.Project) -> str:
        """Lose the last reply after the provider has received the request."""
        attempts.append(project.id)
        if project.id == ids[-1]:
            raise TimeoutError
        record_subscription(db, tracker_id, project.id, "registered")
        return "registered"

    def post(token: str) -> dict[str, Any]:
        """Submit one confirmed page."""
        result: dict[str, Any] = trackers.check_missing_hooks(
            tracker,
            trackers.MissingHookCheck(continuation=token),
            db=scope.db,
            current_user=scope.user,
        )
        return result

    monkeypatch.setattr(trackers, "_check_hook", check)
    first = post(hook_preview(scope)["continuation"])
    assert first["remaining"] == 2 and attempts == ids[:10]
    record_subscription(scope.db, tracker, ids[10], "registered")
    record_subscription(scope.db, tracker, ids[-1], "pending")
    fresh = hook_preview(scope)
    assert fresh["matched"] == 2
    with pytest.raises(HTTPException) as changed:
        post(first["continuation"])
    assert changed.value.status_code == 409 and attempts == ids[:10]

    result = post(fresh["continuation"])
    assert result["failed"] and result["continuation"] is None
    assert result["outcomes"] == {"registered": 1} and result["remaining"] == 1
    with pytest.raises(HTTPException) as replay:
        post(fresh["continuation"])
    assert replay.value.status_code == 409
    assert attempts == ids[:10] + ids[-2:]
    assert hook_preview(scope)["matched"] == 1


def test_concurrent_hook_claims(db_engine: Engine) -> None:
    """Race two connections on both a missing receipt and a pending revision."""
    from preloop.models.crud.tracker_hook_receipt import (
        claim_missing_hook,
        missing_hook_projects,
    )

    with Session(db_engine) as db:
        account = crud.crud_account.create(
            db, obj_in={"organization_name": "Example"}
        ).id
    try:
        with Session(db_engine) as db:
            tracker = crud.crud_tracker.create(
                db,
                obj_in={
                    "name": "Example",
                    "account_id": account,
                    "tracker_type": "github",
                },
            )
            tracker_id = tracker.id
            revision = tracker.last_updated
            org = CRUDBase(models.Organization).create(
                db,
                obj_in={
                    "tracker_id": tracker_id,
                    "identifier": "example",
                    "name": "Example",
                },
            )
            CRUDBase(models.TrackerScopeRule).create(
                db,
                obj_in={
                    "tracker_id": tracker_id,
                    "scope_type": "ORGANIZATION",
                    "rule_type": "INCLUDE",
                    "identifier": org.identifier,
                },
            )
            CRUDBase(models.Project).create(
                db,
                obj_in={
                    "name": "api",
                    "slug": "example/api",
                    "identifier": "41",
                    "organization_id": org.id,
                },
            )
            db.commit()
        ready = Barrier(2)

        def claim(_: int) -> bool:
            """Read the same revision before allowing either writer to commit."""
            with Session(db_engine) as db:
                args = (db, account, tracker_id)
                (target,) = missing_hook_projects(*args, after=None)
                ready.wait(timeout=10)
                return claim_missing_hook(*args, target, revision) is not None

        with ThreadPoolExecutor(max_workers=2) as pool:
            for _ in range(2):
                assert sorted(pool.map(claim, range(2))) == [False, True]
    finally:
        with Session(db_engine) as db:
            crud.crud_account.delete(db, id=account)
