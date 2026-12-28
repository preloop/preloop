"""Account delivery rules over authorized recorded facts."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_briefing
from preloop.models import models
from tests.api.test_briefing_traffic import ROOT
from tests.api.test_console_navigation import _seed
from tests.api.test_console_preferences import _member, _save
from tests.models.crud.test_overview_pulse import _audit, _session
from tests.permission_helpers import grant_permission

HOME = ROOT + "delivery?measure=definition"
DEFINITION = ROOT + "delivery/definition"
PREVIEW = ROOT + "delivery/preview"
OPTIONS = ROOT + "delivery/options"


def test_definition(
    client: TestClient, test_user: models.User, db_session: Session
) -> None:
    """Preview is side-effect free. Saving is explicit and conditional."""
    assert client.get(DEFINITION).status_code == 403
    scope = _save(client, new_console=True)["scope"]
    now = datetime.now(UTC)
    for n in range(10):
        db_session.add(
            models.IssueCostPullRequest(
                account_id=test_user.account_id,
                pr_key=f"https://example.com/org/project/pull/{n}",
                merged_at=now if n else None,
            )
        )
    db_session.flush()
    current = client.get(DEFINITION).json()
    assert current["revision"] == 0 and current["can_manage"]
    assert [r["kind"] for r in current["rules"]] == ["merge", "issue"]
    assert current["result"]["headline"] == 9
    assert len(current["result"]["items"]) == 6
    _audit(
        db_session,
        test_user.account_id,
        "tool_call",
        "executed",
        now,
        {"arg": "private"},
        "publish",
    )
    _audit(db_session, test_user.account_id, "tool_call", "failed", now, {}, "publish")
    db_session.flush()
    db_session.add(
        models.ToolConfiguration(account_id=test_user.account_id, tool_name="publish")
    )
    db_session.flush()
    _audit(
        db_session,
        test_user.account_id,
        "tool_call",
        "pending_approval",
        now,
        {},
        "publish",
    )
    _audit(
        db_session,
        test_user.account_id,
        "approval_tool_executed",
        "executed",
        now,
        {"tool_name": "publish"},
        str(uuid4()),
    )
    db_session.flush()
    from preloop.models.crud.approval_workflow import stage_member_route

    stage_member_route(db_session, test_user.account_id, test_user.id)
    private = client.get(OPTIONS + "?kind=approval&search=Member%20approval")
    assert private.status_code == 200 and not private.json()["items"]
    choices = client.get(OPTIONS + "?kind=tool&search=publish").json()
    assert choices["items"][0]["label"] == "publish"
    rule = {"kind": "tool", "target": choices["items"][0]["target"]}
    draft = {"revision": 0, "scope": scope, "range": "30d", "rules": [rule]}
    preview = client.post(PREVIEW, json=draft)
    assert preview.json()["result"]["headline"] == 2
    assert preview.json()["saved_total"] == 9
    assert "private" not in preview.text
    assert client.get(HOME).json()["headline"] == 9
    assert client.put(DEFINITION, json=draft).status_code == 422
    draft["confirm"] = True
    assert client.put(DEFINITION, json=draft).json()["revision"] == 1
    assert client.get(HOME).json()["details"]["counts"] == {"tool": 2}
    assert client.put(DEFINITION, json=draft).status_code == 409
    draft["revision"] = 1
    for rules in [
        [],
        [rule, rule],
        [{"kind": "session", "target": str(uuid4())}],
        [{"kind": "tool"}],
    ]:
        assert client.put(DEFINITION, json={**draft, "rules": rules}).status_code == 422
    assert client.put(DEFINITION, json={**draft, "scope": "f" * 64}).status_code == 409
    assert client.get(DEFINITION).json()["revision"] == 1


def test_outputs_are_named_only_to_readers_who_may_see_them(
    client: TestClient,
    test_user: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A merged request is named with view_projects, linked with view_cost."""
    _save(client, new_console=True)
    url = "https://example.com/org/project/pull/7"
    db_session.add(
        models.IssueCostPullRequest(
            account_id=test_user.account_id, pr_key=url, merged_at=datetime.now(UTC)
        )
    )
    db_session.flush()
    (item,) = client.get(HOME).json()["items"]
    assert (item["subject"], item["pull_request"]) == ("org/project#7", url)

    monkeypatch.setattr(console_briefing, "members_have_full_access", lambda: False)
    for rights, subject in (
        (["view_flows", "view_projects"], "org/project#7"),
        (["view_flows", "view_cost"], "Pull request"),
    ):
        monkeypatch.setattr(
            console_briefing, "get_user_permissions", lambda *_, r=rights: r
        )
        children = {"flows": ["flows"]}
        if "view_cost" in rights:
            children["spend"] = ["spend"]
        monkeypatch.setattr(
            console_briefing, "permitted_children", lambda *_, c=children: c
        )
        response = client.get(HOME)
        (item,) = response.json()["items"]
        assert item["subject"] == subject
        assert "pull_request" not in item and url not in response.text


def test_scoped_delivery_sources(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject foreign ids and narrow editors. Count all rows before paging."""
    scope = _save(client, new_console=True)["scope"]
    now = datetime.now(UTC)
    agent = _seed(db_session, test_user, "agent")
    foreign = _seed(db_session, test_viewer_user, "agent")
    workflow = _seed(db_session, test_user, "workflow")
    session = _session(db_session, test_user.account_id, "private")
    session.runtime_principal_type = "managed_agent"
    session.runtime_principal_id = str(agent.id)
    session.ended_at = now.replace(tzinfo=None)
    agent.runtime_session_id = session.id
    usage = _seed(db_session, test_user, "paid")
    usage.estimated_cost = 4
    usage.runtime_session_id = session.id
    for status in ("approved", "declined", "pending"):
        db_session.add(
            models.ApprovalRequest(
                account_id=test_user.account_id,
                approval_workflow_id=workflow.id,
                status=status,
                tool_name="private",
                tool_args={},
                resolved_at=session.ended_at,
            )
        )
    for tool, automatic, ai in [
        ("example", "bypass", False),
        ("example", "timeout", False),
        ("example", None, True),
        ("ask_user", None, False),
    ]:
        db_session.add(
            models.ApprovalRequest(
                account_id=test_user.account_id,
                approval_workflow_id=workflow.id,
                status="approved",
                auto_approved_reason=automatic,
                decided_by_ai=ai,
                tool_name=tool,
                tool_args={},
                resolved_at=session.ended_at,
            )
        )
    for kind in ("document", "generated_file", "screenshot"):
        db_session.add(
            models.RuntimeSessionArtifact(
                account_id=test_user.account_id,
                runtime_session_id=session.id,
                source="test",
                kind=kind,
                content_type="text/plain",
                size_bytes=1,
                sha256="d" * 64,
                created_at=now,
                name="private",
            )
        )
    for i in range(52):
        db_session.add(
            models.ApprovalWorkflow(
                account_id=test_user.account_id, name=f"Check {i:02}"
            )
        )
    db_session.flush()
    assert (
        client.get(OPTIONS + "/count?kind=approval&search=Check").json()["total"] == 52
    )
    assert (
        len(
            client.get(OPTIONS + "?kind=approval&search=Check&offset=50").json()[
                "items"
            ]
        )
        == 2
    )
    assert str(foreign.id) not in client.get(OPTIONS + "?kind=session").text
    draft = {
        "revision": 0,
        "scope": scope,
        "rules": [
            {"kind": "session", "target": str(agent.id)},
            {"kind": "artifact", "target": "document"},
            {"kind": "approval", "target": str(workflow.id)},
        ],
        "confirm": True,
    }
    assert (
        client.put(
            DEFINITION,
            json={**draft, "rules": [{"kind": "session", "target": str(foreign.id)}]},
        ).status_code
        == 422
    )
    response = client.put(DEFINITION, json=draft)
    assert response.status_code == 200 and "private" not in response.text
    first = client.get(HOME + "&limit=1").json()
    assert first["details"]["counts"] == {"session": 1, "artifact": 1, "approval": 1}
    samples = response.json()["result"]["items"]
    assert {item["subject"] for item in samples} == {
        "Agent session",
        "Request",
        "document",
    }
    assert first["details"]["attributed"] == 2
    assert first["details"]["per_output_usd"] is None
    assert client.get(HOME + "&kind=artifact").json()["details"]["per_output_usd"] == 2
    cursor = first["next_cursor"]
    assert (
        client.get(HOME + "&cursor=" + cursor).json()["items"][0]["id"]
        != first["items"][0]["id"]
    )
    assert client.get(HOME + "&kind=artifact&cursor=" + cursor).status_code == 409
    assert (
        client.put(
            DEFINITION,
            json={
                **draft,
                "revision": 1,
                "rules": [{"kind": "merge"}, {"kind": "issue"}],
            },
        ).status_code
        == 200
    )
    assert client.get(HOME + "&cursor=" + cursor).status_code == 409
    monkeypatch.setattr(console_briefing, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_briefing,
        "get_user_permissions",
        lambda *_: ["view_flows", "edit_flows"],
    )
    assert not client.get(DEFINITION).json()["can_manage"]
    assert client.put(DEFINITION, json=draft).status_code == 403
    assert client.get(OPTIONS + "?kind=approval").status_code == 403
    monkeypatch.setattr(console_briefing, "own_work_user_id", lambda *_: test_user.id)
    masked = client.get(DEFINITION).json()
    assert masked["result"]["headline"] is None and not masked["can_manage"]
    assert masked["rules"] == [{"available": False}] * 2


def test_closed_dates(
    client: TestClient,
    test_user: models.User,
    db_session: Session,
) -> None:
    """A later update must not re-date a recorded or proxy closure."""
    from preloop.models.crud import crud_issue

    _save(client, new_console=True)
    ci = _seed(db_session, test_user, "ci")
    project = db_session.get(models.Project, ci.project_id)
    assert project
    db_session.add(
        models.TrackerScopeRule(
            tracker_id=ci.tracker_id,
            scope_type="ORGANIZATION",
            rule_type="INCLUDE",
            identifier=project.organization.identifier,
        )
    )
    stamp = datetime.now(UTC).replace(tzinfo=None)
    old = stamp - timedelta(days=12)
    for i, closed in enumerate([old, stamp, None]):
        issue = models.Issue(
            project_id=ci.project_id,
            tracker_id=ci.tracker_id,
            external_id=str(i),
            status="closed",
            title="private",
            last_updated_external=old,
            closed_at=closed,
        )
        db_session.add(issue)
        db_session.flush()
        crud_issue.update(
            db_session, db_obj=issue, obj_in={"last_updated_external": stamp}
        )
    data = client.get(HOME + "&range=7d").json()
    assert data["headline"] == 1 and data["prior"] == 2
    month = client.get(HOME + "&range=30d").json()
    assert month["headline"] == 3 and month["coverage"]["estimated_dates"]


def test_provider_closure_backfill(
    test_user: models.User,
    db_session: Session,
) -> None:
    """An unchanged sync can replace an estimated date without moving the issue."""
    from preloop.sync.scanner.core import TrackerClient

    ci = _seed(db_session, test_user, "ci")
    project = db_session.get(models.Project, ci.project_id)
    assert project
    stamp = datetime.now(UTC).replace(tzinfo=None)
    earlier = stamp - timedelta(days=14)
    issue = models.Issue(
        project_id=ci.project_id,
        tracker_id=ci.tracker_id,
        external_id="100",
        status="closed",
        title="Example",
        last_updated_external=stamp,
        updated_at=stamp,
    )
    db_session.add(issue)
    db_session.flush()
    scanner = object.__new__(TrackerClient)
    scanner.tracker = project.organization.tracker
    scanner.client = Mock()
    scanner.client.transform_issue.return_value = {
        "external_id": "100",
        "updated_at": stamp,
        "last_updated_external": stamp,
        "status": "closed",
    }
    row, changed = scanner.ingest_issue(
        db_session, project, {"closed_at": earlier.isoformat() + "Z"}
    )
    assert not changed and row.closed_at == earlier and row.updated_at == stamp


def test_delivery_volume(
    client: TestClient, test_user: models.User, db_session: Session
) -> None:
    """The definition counts every record, even beyond the older feed cap."""
    scope = _save(client, new_console=True)["scope"]
    now = datetime.now(UTC)
    db_session.add_all(
        [
            models.IssueCostPullRequest(
                account_id=test_user.account_id,
                pr_key=f"https://example.com/team/project/-/merge_requests/{i}",
                merged_at=now,
            )
            for i in range(2051)
        ]
    )
    db_session.flush()
    data = client.get(HOME + "&limit=50").json()
    assert data["headline"] == 2051 and len(data["items"]) == 50
    assert data["details"]["counts"] == {"merge_request": 2051}
    draft = {
        "scope": scope,
        "revision": 0,
        "rules": [{"kind": "merge", "target": "pull_request"}],
    }
    assert client.post(PREVIEW, json=draft).json()["result"]["headline"] == 0
    assert (
        client.post(
            PREVIEW, json={**draft, "rules": [*draft["rules"], {"kind": "merge"}]}
        ).status_code
        == 422
    )


def test_membership_boundary(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Share a definition within the account without sharing personal authority."""
    scope = _save(client, new_console=True)["scope"]
    body = {
        "scope": scope,
        "revision": 0,
        "rules": [{"kind": "merge"}],
        "confirm": True,
    }
    assert client.put(DEFINITION, json=body).status_code == 200
    peer = _member(db_session, test_user.account_id)
    grant_permission(db_session, peer, "view_flows")
    app.dependency_overrides[get_current_active_user] = lambda: peer
    peer_scope = _save(client, new_console=True)["scope"]
    assert client.get(DEFINITION).json()["revision"] == 1
    assert client.put(DEFINITION, json=body).status_code == 409
    monkeypatch.setattr(console_briefing, "members_have_full_access", lambda: False)
    monkeypatch.setattr(
        console_briefing,
        "get_user_permissions",
        lambda *_: ["edit_flows", "view_flows"],
    )
    assert not client.get(DEFINITION).json()["can_manage"]
    assert (
        client.put(
            DEFINITION, json={**body, "scope": peer_scope, "revision": 1}
        ).status_code
        == 403
    )
    app.dependency_overrides[get_current_active_user] = lambda: test_viewer_user
    _save(client, new_console=True)
    assert client.get(DEFINITION).json()["revision"] == 0


def test_webhook_closure_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """Webhook and scan use the same normalized provider close time."""
    from preloop.services import issue_intake

    scanner = Mock()
    scanner.client.transform_issue_webhook.return_value = {"status": "closed"}
    monkeypatch.setattr(issue_intake, "TrackerClient", Mock(return_value=scanner))
    values = issue_intake.issue_values_from_payload(
        models.Tracker(),
        models.Project(),
        {"key": "EX-1", "fields": {"resolutiondate": "2026-01-04T06:00:00+02:00"}},
        tracker_type="jira",
    )
    assert values["closed_at"] == datetime(2026, 1, 4, 4)


def test_session_ownership(
    client: TestClient, test_user: models.User, db_session: Session
) -> None:
    """A per-run suffix and a shared prefix must resolve to just one agent."""
    scope = _save(client, new_console=True)["scope"]
    first = _seed(db_session, test_user, "agent")
    second = _seed(db_session, test_user, "agent")
    first.session_source_id = "build"
    second.session_source_id = "build-linux"
    for suffix in ("build-linux:1", "build-linux-2", "build:3", "build:4"):
        run = _session(db_session, test_user.account_id, suffix)
        run.session_source_type = "client"
        run.session_source_id = suffix
        if suffix != "build:4":
            run.ended_at = datetime.now(UTC).replace(tzinfo=None)
    db_session.flush()
    for targets, n in [([first], 1), ([second], 2), ([first, second], 3)]:
        draft = {
            "scope": scope,
            "revision": 0,
            "rules": [{"kind": "session", "target": str(a.id)} for a in targets],
        }
        assert client.post(PREVIEW, json=draft).json()["result"]["headline"] == n
