"""Weekly velocity with synthetic tracker and forge facts."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import velocity
from preloop.services.velocity import Grouping, build_report, read_pulls

END = datetime(2026, 12, 28, tzinfo=UTC)


def at(days: int) -> str:
    """Return a timestamp before the exclusive week boundary."""
    return (END - timedelta(days=days)).isoformat()


def ticket(key: str, **fields: Any) -> dict[str, Any]:
    """Build a Linear issue independent of any flow execution."""
    return dict(
        {
            "id": key,
            "key": key,
            "url": "https://linear.app/example/issue/" + key,
            "team": {"id": "a", "name": "API"},
            "createdAt": at(9),
            "startedAt": at(7),
        },
        **fields,
    )


def pull(number: int, **fields: Any) -> dict[str, Any]:
    """Build a merged change."""
    return dict(
        {
            "url": f"https://github.com/example/api/pull/{number}",
            "repo": "example/api",
            "created_at": at(4),
            "merged_at": at(2),
        },
        **fields,
    )


def test_periods_and_evidence() -> None:
    """Include unattached work and exclude ambiguous links and reversed times."""
    issues = [
        ticket("API-1", completedAt=at(1)),
        ticket("API-2", startedAt=None),
        ticket("API-3", startedAt=at(11)),
        ticket("API-4", attachments=[{"url": pull(4)["url"]}]),
        ticket("API-5", createdAt=at(7), canceledAt=at(2)),
    ]
    prs = [
        pull(1, title="API-1 fix"),
        pull(2, source_branch="feature/api-2-thing"),
        pull(3, description="Fixes API-3"),
        pull(4),
        pull(5, title="API-10"),
        pull(6, title="API-2 API-3"),
        pull(7, merged_at=at(0)),
    ]
    result = build_report(issues, prs, {}, END, "codebase")
    current, previous = result[0]["weeks"]
    assert current["opened"] == ["API-5"]
    assert current["closed"] == ["API-1"]
    assert len(current["open"]) == 3
    assert len(previous["open"]) == 4
    assert len(previous["opened"]) == 4
    assert len(current["unlinked"]) == 2 and len(current["merged"]) == 6
    assert current["times"]["total"]["median"] == 7 * 24
    assert current["times"]["total"]["n"] == 4
    assert current["times"]["start"]["n"] == 2
    assert current["times"]["review"]["p90"] == 48
    assert previous["times"]["total"]["median"] is None


def test_ambiguous_workspace_and_small_samples() -> None:
    """Duplicate keys across two workspaces cannot identify one issue."""
    issues = [ticket("API-1"), ticket("API-1", id="other")]
    week = build_report(issues, [pull(1, title="API-1")], {}, END, "codebase")[0][
        "weeks"
    ][0]
    assert len(week["unlinked"]) == 1
    assert (
        build_report(issues[:1], [pull(1, title="API-1")], {}, END, "team")[0]["weeks"][
            0
        ]["times"]["total"]["median"]
        is None
    )


@pytest.mark.asyncio
async def test_read_forge_without_agent() -> None:
    """Read past the first page and exclude unmerged closed changes."""

    class Forge:
        tracker_type = "github"

        async def list_pull_requests(
            self, state: str, limit: int, page: int
        ) -> dict[str, Any]:
            assert state == "closed"
            return {
                "items": [pull(page, merged_at=None if page == 1 else at(1))],
                "has_more": page == 1,
            }

    rows, partial = await read_pulls(
        Forge(), "example/api", END - timedelta(days=14), END
    )
    assert not partial and [r["url"] for r in rows] == [pull(2)["url"]]


def test_account_and_scope(db_session: Session, test_user: models.User) -> None:
    """Foreign, inactive and excluded projects never contribute facts."""
    db = db_session
    tracker = models.Tracker(
        account_id=test_user.account_id, tracker_type="linear", name="Example"
    )
    db.add(tracker)
    db.flush()
    org = models.Organization(name="Team", identifier="t", tracker_id=tracker.id)
    db.add(org)
    db.flush()
    project = models.Project(name="Project", identifier="t:p", organization_id=org.id)
    db.add(project)
    db.add(
        models.TrackerScopeRule(
            tracker_id=tracker.id,
            scope_type="ORGANIZATION",
            rule_type="INCLUDE",
            identifier="t",
        )
    )
    db.flush()
    db.add(
        models.Issue(
            project_id=project.id,
            tracker_id=tracker.id,
            external_id="one",
            key="API-1",
            title="Example",
            meta_data={"linear": ticket("API-1")},
        )
    )
    db.add(
        models.Issue(
            project_id=project.id,
            tracker_id=tracker.id,
            external_id="two",
            key="API-2",
            title="Removed",
            status="removed",
            meta_data={"linear": ticket("API-2")},
        )
    )
    db.flush()
    account = test_user.account_id
    foreign = uuid4()
    assert [p.id for p in velocity.projects(db, account)] == [project.id]
    assert not velocity.projects(db, foreign)
    assert [i["key"] for i in velocity.issues(db, account, project.id, END)] == [
        "API-1"
    ]
    assert not velocity.issues(db, foreign, project.id, END)
    project.is_active = False
    db.flush()
    assert not velocity.issues(db, account, project.id, END)


def test_person_opt_in(
    client: Any,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Only the account owner can opt in, and the other account stays off."""
    from tests.api.test_console_preferences import _save
    from preloop.models.crud import crud_account

    _save(client, new_console=True)
    path = "/api/v1/delivery-reports/velocity"
    assert client.get(path + "?group=person").status_code == 403
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    account.primary_user_id = test_user.id
    db_session.flush()
    assert client.put(path + "/people", json={"enabled": True}).status_code == 200
    assert client.get(path + "?group=person").status_code == 200
    assert velocity.people_enabled(db_session, test_user.account_id)
    assert not velocity.people_enabled(db_session, test_viewer_user.account_id)
    assert client.put(path + "/people", json={"enabled": False}).status_code == 200
    assert client.get(path + "?group=person").status_code == 403


def test_repository_ci_and_person_grouping() -> None:
    """A person's work cannot inherit the repository's CI results."""
    from preloop.services.ci_health.models import CiJob, CiRun

    then = END - timedelta(days=1)
    runs = []
    for state in ("success", "failure"):
        job = CiJob(
            "1",
            "test",
            state,
            then,
            then + timedelta(seconds=30),
            then + timedelta(seconds=90),
        )
        runs.append(
            CiRun(
                state,
                "Checks",
                "main",
                "push",
                "abc",
                state,
                then,
                then,
                jobs=[job],
                jobs_complete=True,
            )
        )
    data = {"example/api": runs}
    issues = [ticket("API-1", assignee={"id": "user", "name": "Example"})]
    changes = [pull(1, title="API-1")]
    result = build_report(issues, changes, data, END, "repository")[0]
    ci = result["weeks"][0]["ci"]
    assert ci["queue_p50_s"] == 30 and ci["run_wall_p95_s"] == 90
    assert ci["success_rate"] == 0.5 and ci["runner_minutes"] == 2
    assert ci["flaky"] == ["example/api · Checks · test"]
    person = build_report(issues, changes, data, END, "person")[0]
    assert person["name"] == "Example" and "ci" not in person["weeks"][0]


@pytest.mark.asyncio
async def test_ci_survives_pr_outage(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing pull-request scope must not hide a successful CI read."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from preloop.services.velocity import collect
    from preloop.sync.exceptions import TrackerPermissionError

    repo = SimpleNamespace(
        id=uuid4(),
        slug="example/api",
        organization_id=uuid4(),
        organization=SimpleNamespace(tracker=SimpleNamespace(tracker_type="github")),
    )
    monkeypatch.setattr(velocity, "projects", lambda *_: [repo])
    monkeypatch.setattr("preloop.services.delivery_schedule.permitted", lambda *_: True)
    client = SimpleNamespace(
        tracker_type="github",
        list_pull_requests=AsyncMock(side_effect=TrackerPermissionError("forbidden")),
    )
    monkeypatch.setattr(
        "preloop.api.common.get_tracker_client", AsyncMock(return_value=client)
    )
    scan = AsyncMock(return_value=SimpleNamespace(runs=[], partial=False))
    monkeypatch.setattr(
        "preloop.services.ci_health.tool._adapter",
        lambda *_: SimpleNamespace(scan=scan),
    )
    data = await collect(db_session, test_user, END, "codebase")
    scan.assert_awaited_once()
    assert data["warnings"] and not data["has_forge"]


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["team", "person", "codebase", "repository"])
@pytest.mark.parametrize("unique", [True, False])
async def test_scoped_collection(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    group: Grouping,
    unique: bool,
) -> None:
    """Preserve conflicts, distinguish zero linked issues and skip unused CI."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from preloop.services.velocity import collect

    projects = [
        SimpleNamespace(
            id=uuid4(),
            slug="example/api",
            organization_id=uuid4(),
            organization=SimpleNamespace(tracker=SimpleNamespace(tracker_type=kind)),
        )
        for kind in ("linear", "github")
    ]
    monkeypatch.setattr(velocity, "projects", lambda *_: projects)
    monkeypatch.setattr(
        velocity, "issues", lambda *_: [ticket("API-1"), ticket("API-2")]
    )
    monkeypatch.setattr("preloop.services.delivery_schedule.permitted", lambda *_: True)
    items = [pull(1, title="API-1 API-2")]
    if unique:
        items.append(pull(2, title="API-1"))
    client = SimpleNamespace(
        tracker_type="github",
        list_pull_requests=AsyncMock(return_value={"items": items, "has_more": False}),
    )
    monkeypatch.setattr(
        "preloop.api.common.get_tracker_client", AsyncMock(return_value=client)
    )
    scan = AsyncMock(return_value=SimpleNamespace(runs=[], partial=False))
    adapter = Mock(return_value=SimpleNamespace(scan=scan))
    monkeypatch.setattr("preloop.services.ci_health.tool._adapter", adapter)
    data = await collect(db_session, test_user, END, group, "example/api")
    if group in {"team", "person"}:
        adapter.assert_not_called()
    else:
        scan.assert_awaited_once()
    groups = data["groups"]
    assert sum(len(g["weeks"][0]["unlinked"]) for g in groups) == 1
    assert sum(len(g["issues"]) for g in groups) == int(unique)
    assert data["has_issues"]
    assert not data["has_ci"]


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["codebase", "repository", "team", "person"])
async def test_separate_ci_collection(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    group: Grouping,
) -> None:
    """Load activity without CI, retaining partial jobs on the follow-up."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from preloop.services.ci_health.models import CiRun
    from preloop.services.velocity import collect

    projects = [
        SimpleNamespace(
            id=uuid4(),
            slug="example/api",
            organization_id=uuid4(),
            organization=SimpleNamespace(tracker=SimpleNamespace(tracker_type=kind)),
        )
        for kind in ("linear", "github")
    ]
    monkeypatch.setattr(velocity, "projects", lambda *_: projects)
    issues = Mock(return_value=[ticket("API-1")])
    monkeypatch.setattr(velocity, "issues", issues)
    monkeypatch.setattr("preloop.services.delivery_schedule.permitted", lambda *_: True)
    client = SimpleNamespace(
        tracker_type="github",
        list_pull_requests=AsyncMock(
            return_value={"items": [pull(1)], "has_more": False}
        ),
    )
    monkeypatch.setattr(
        "preloop.api.common.get_tracker_client", AsyncMock(return_value=client)
    )
    then = END - timedelta(days=1)
    runs = [
        CiRun(
            str(i),
            "Build",
            "main",
            "push",
            "abc",
            "success",
            then,
            then,
            jobs_complete=i == 0,
        )
        for i in range(2)
    ]
    scan = AsyncMock(return_value=SimpleNamespace(runs=runs, partial=True))
    monkeypatch.setattr(
        "preloop.services.ci_health.tool._adapter",
        lambda *_: SimpleNamespace(scan=scan),
    )
    first = await collect(db_session, test_user, END, group, section="activity")
    scan.assert_not_awaited()
    assert first["has_forge"] and first["has_issues"]
    assert first["ci_available"] == (group in {"codebase", "repository"})
    second = await collect(db_session, test_user, END, group, section="ci")
    issues.assert_called_once()
    client.list_pull_requests.assert_awaited_once()
    if not first["ci_available"]:
        scan.assert_not_awaited()
        return
    scan.assert_awaited_once()
    assert scan.await_args is not None
    assert scan.await_args.kwargs["until"] == END
    assert second["groups"][0]["name"] == first["groups"][0]["name"]
    assert second["groups"][0]["weeks"][0]["ci"]["covered"] == 1
    assert any("1 of 2 listed runs" in warning for warning in second["warnings"])
