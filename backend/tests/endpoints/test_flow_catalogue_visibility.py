"""A readable Flow definition need not imply access to its runs."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows, work_cases
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.event import FLOW_COMMIT_SKIP_EVENT
from preloop.plugins import account_hooks
from preloop.services.member_scope import own_work_user_id
from preloop.utils import permissions

SINCE = datetime(2026, 1, 1, tzinfo=UTC)


def _member(db: Session, account: models.Account, role: str) -> models.User:
    """Assign one seeded role to a synthetic member without credentials."""
    user = CRUDBase(models.User).create(
        db,
        obj_in=dict(
            account_id=account.id,
            username=f"reader-{role}",
            email=f"{role}@example.com",
            is_active=True,
        ),
        commit=False,
    )
    grant = crud.crud_role.get_by_name(db, name=role, account_id=None)
    assert grant and grant.is_system_role
    CRUDBase(models.UserRole).create(
        db, obj_in=dict(user_id=user.id, role_id=grant.id), commit=False
    )
    return user


def _reader(db: Session, user: models.User) -> TestClient:
    """Register Flow and case reads with a local human reader."""
    app = FastAPI()
    app.include_router(flows.router)
    app.include_router(work_cases.router)
    app.dependency_overrides[flows.get_db] = lambda: db
    app.dependency_overrides[flows.get_current_actor] = lambda: user
    app.dependency_overrides[flows.get_current_active_user] = lambda: user
    return TestClient(app)


def _flow(db: Session, creator: models.User, name: str, **fields: Any) -> models.Flow:
    """Insert a definition without provisioning resources."""
    return CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            name=name,
            account_id=creator.account_id,
            created_by_user_id=creator.id,
            prompt_template="Example",
            agent_config={},
            is_enabled=True,
            **fields,
        ),
        commit=False,
    )


def _run(db: Session, flow: models.Flow, day: int, status: str) -> models.FlowExecution:
    """Add stored outcome, subject and metering metadata only."""
    when = SINCE.replace(tzinfo=None) + timedelta(days=day)
    run = CRUDBase(models.FlowExecution).create(
        db,
        obj_in=dict(
            flow_id=flow.id,
            status=status,
            start_time=when,
            end_time=when,
            trigger_event_details={
                "_subject": {"text": "Example", "url": "https://example.com/change"}
            },
        ),
        commit=False,
    )
    CRUDBase(models.ApiUsage).create(
        db,
        obj_in=dict(
            account_id=flow.account_id,
            user_id=flow.created_by_user_id,
            endpoint="/example",
            method="POST",
            action_type="model_gateway",
            status_code=200,
            duration=0.25,
            flow_id=flow.id,
            flow_execution_id=run.id,
            total_tokens=11,
            estimated_cost=1.75,
            timestamp=when,
        ),
        commit=False,
    )
    return run


@pytest.fixture
def readers(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> dict[str, models.User]:
    """Exercise the member resolver and seeded grants instead of full OSS access."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    account = CRUDBase(models.Account).create(
        db_session,
        obj_in=dict(organization_name="Example", members_view_others_work=False),
        commit=False,
    )
    return {
        role: _member(db_session, account, role)
        for role in ("owner", "executor", "viewer", "analyst")
    }


def test_private_run_links(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reusing a definition across grants must discard detail and list links."""
    db = db_session
    creator, peer = readers["viewer"], readers["executor"]
    flow = _flow(db, creator, "Example")
    _run(db, flow, 1, "SUCCEEDED")
    run = _run(db, flow, 2, "FAILED")
    CRUDBase(models.Event).create(
        db,
        obj_in=dict(
            account_id=flow.account_id,
            event_type=FLOW_COMMIT_SKIP_EVENT,
            event_data=dict(
                flow_id=str(flow.id),
                reason="execution_already_exists_for_commit",
                commit_sha="a" * 40,
                existing_execution_id=str(run.id),
                existing_execution_url=f"/console/flows/executions/{run.id}",
                existing_status="FAILED",
            ),
        ),
        commit=False,
    )
    path = f"/flows/{flow.id}"
    for role in ("owner", "analyst", "viewer"):
        detail = _reader(db, readers[role]).get(path)
        assert detail.status_code == 200 and detail.headers["etag"]
        body = detail.json()
        assert body["recent_commit_trigger_skips"][0]["existing_execution_id"] == str(
            run.id
        )
        assert body["execution_stats"]["runs"] == 2
        expected = None if role == "viewer" else 3.5
        assert body["execution_stats"]["estimated_cost"] == expected

    client = _reader(db, peer)
    assert own_work_user_id(db, peer) == peer.id
    page = client.get("/flows/executions", params={"flow_id": str(flow.id)})
    assert page.json() == [] and page.headers["X-Total-Count"] == "0"
    assert client.get(f"/flows/executions/{run.id}").status_code == 404
    skips = Mock(wraps=crud.crud_event.recent_flow_commit_skips)
    monkeypatch.setattr(crud.crud_event, "recent_flow_commit_skips", skips)
    for url in (path, "/flows", "/flows/summary?include_stats=true"):
        response = client.get(url)
        assert response.status_code == 200
        row = response.json() if url == path else response.json()[0]
        assert row["name"] == flow.name and row["execution_stats"] is None
        assert row.get("recent_commit_trigger_skips", []) == []
        assert str(run.id) not in response.text
    skips.assert_not_called()


def test_catalogue_scope(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scope both ranking subqueries, the count and all page decorations."""
    db = db_session
    reader = readers["executor"]
    own = _flow(db, reader, "Mine")
    idle = _flow(db, reader, "Idle")
    peer = _flow(db, readers["viewer"], "Peer")
    retired = _flow(db, reader, "Retired", retired_at=SINCE)
    _run(db, own, 1, "SUCCEEDED")
    _run(db, peer, 2, "FAILED")
    _run(db, peer, 3, "FAILED")
    _run(db, retired, 4, "FAILED")
    permitted = {own.id, idle.id}
    client = _reader(db, reader)
    since = SINCE.isoformat()
    params = {"stats_since": since, "include_stats": "true"}
    executions = flows.crud_flow_execution
    calls: dict[str, Mock] = {}
    for method in (
        "get_execution_stats_for_flows",
        "get_last_runs_for_flows",
        "active_holds",
    ):
        calls[method] = Mock(wraps=getattr(executions, method))
        monkeypatch.setattr(executions, method, calls[method])
    for key in ("runs", "failed", "tokens", "cost", "last_run"):
        response = client.get(
            "/flows/summary", params={**params, "sort": ["-" + key, "flow"], "limit": 1}
        )
        assert response.headers["X-Total-Count"] == "3"
        assert response.json()[0]["name"] == ("Idle" if key == "failed" else "Mine")
    for path in ("/flows", "/flows/summary"):
        result = client.get(path, params=params)
        rows = {r["name"]: r["execution_stats"] for r in result.json()}
        assert rows["Peer"] is None
        assert rows["Idle"]["runs"] == 0 and rows["Idle"]["last_run"] is None
        assert rows["Mine"]["cost"] == 1.75 and rows["Mine"]["runs"] == 1
        for observer in calls.values():
            call = observer.call_args
            assert set(call.kwargs.get("flow_ids") or call.args[1]) == permitted
    for filters, count in [
        ({"search": "Draft"}, 1),
        ({"status": "enabled"}, 2),
        ({"status": "failing"}, 0),
        ({"status": "retired"}, 1),
        ({"include_retired": "true", "status": "failing"}, 1),
    ]:
        page = client.get("/flows/summary", params={**params, **filters, "limit": 0})
        assert page.json() == [] and page.headers["X-Total-Count"] == str(count)
    assert client.get("/flows/summary?sort=flow&skip=2").json()[0]["name"] == "Peer"

    ranked = client.get("/flows/summary", params={**params, "sort": ["runs", "flow"]})
    assert [r["name"] for r in ranked.json()] == ["Idle", "Mine", "Peer"]
    assert (
        client.get("/flows/summary?status=retired&include_stats=true").json()[0][
            "execution_stats"
        ]["last_run"]["status"]
        == "FAILED"
    )
    for observer in calls.values():
        observer.reset_mock()
    assert (
        client.get("/flows/summary?q=Peer&include_stats=true").json()[0][
            "execution_stats"
        ]
        is None
    )
    for observer in calls.values():
        observer.assert_not_called()

    ranked_ids: list[set[UUID]] = []
    original = flows.FlowListQuery.matching_ids

    def observe(
        query: flows.FlowListQuery,
        db: Session,
        *,
        visible: list[UUID],
        ordered: bool = False,
    ) -> list[UUID]:
        """Record the candidates passed to SQL after per-resource decisions."""
        ranked_ids.append(set(visible))
        return original(query, db, visible=visible, ordered=ordered)

    monkeypatch.setattr(flows.FlowListQuery, "matching_ids", observe)

    def decision(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        """Independently refuse one definition and the cost grant."""
        denied = action == "view_cost" or getattr(resource, "id", None) == peer.id
        return account_hooks.Decision("deny" if denied else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", decision)
    broad = _reader(db, readers["analyst"])
    assert broad.get(f"/flows/{peer.id}").status_code == 404
    assert broad.get("/flows/summary?sort=flow&sort=-cost").status_code == 403
    result = broad.get("/flows/summary", params={**params, "sort": "-runs"})
    assert result.headers["X-Total-Count"] == "2"
    assert ranked_ids == [permitted]
    first = result.json()[0]["execution_stats"]
    assert first["runs"] == 1 and first["token_usage"] is first["cost"] is None
    assert broad.get("/flows/count?never_run=false").json() == {
        "matched": 1,
        "total": 2,
    }
    assert (
        broad.get(
            "/flows/summary",
            params={"status": "failing", "stats_since": since, "limit": 0},
        ).headers["X-Total-Count"]
        == "0"
    )
    assert ranked_ids == [permitted, permitted]


def test_selection_matches_the_list(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Select all names exactly the flows that the filtered list pages through."""
    db = db_session
    reader = readers["executor"]
    failing = _flow(db, reader, "Failing", trigger_event_source="manual")
    _flow(db, reader, "Paused").is_enabled = False
    _flow(db, reader, "Code", agent_type="mcp_code")
    _flow(db, reader, "Retired", retired_at=SINCE)
    peer = _flow(db, readers["viewer"], "Peer")
    _run(db, failing, 1, "FAILED")
    db.flush()
    client = _reader(db, reader)

    def compare(reader_client: TestClient) -> dict[str, list[str]]:
        """Read both contracts with each filter and return the names."""
        names = {}
        for key, filters in {
            "all": {},
            "search": {"search": "pau"},
            "paused": {"status": "paused"},
            "failing": {"status": "failing"},
            "custom": {"type": "custom"},
            "none": {"search": "nothing like this"},
        }.items():
            params = {**filters, "stats_since": SINCE.isoformat()}
            listed = reader_client.get("/flows/summary", params=params)
            picked = reader_client.get(
                "/flows/lookup", params={**params, "purpose": "select"}
            )
            assert picked.status_code == 200, picked.text
            assert picked.headers["X-Total-Count"] == listed.headers["X-Total-Count"]
            fields = ("id", "name", "is_enabled", "agent_type")
            assert sorted(picked.json(), key=lambda row: row["id"]) == sorted(
                ({field: row[field] for field in fields} for row in listed.json()),
                key=lambda row: row["id"],
            )
            names[key] = sorted(row["name"] for row in picked.json())
        return names

    assert compare(client) == {
        "all": ["Code", "Failing", "Paused", "Peer"],
        "search": ["Paused"],
        "paused": ["Paused"],
        "failing": ["Failing"],
        "custom": ["Code", "Failing", "Paused", "Peer"],
        "none": [],
    }

    def decision(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        """Refuse one definition."""
        denied = getattr(resource, "id", None) == peer.id
        return account_hooks.Decision("deny" if denied else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", decision)
    assert compare(client)["all"] == ["Code", "Failing", "Paused"]


@pytest.mark.parametrize("purpose", ["ci", "chat"])
def test_binding_lookups_refuse_list_filters(
    db_session: Session, readers: dict[str, models.User], purpose: str
) -> None:
    """A selector that ignored a filter would offer flows outside of it."""
    client = _reader(db_session, readers["executor"])
    params = {"purpose": purpose, "status": "paused"}
    assert client.get("/flows/lookup", params=params).status_code == 422


def test_group_visibility(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Private history cannot set group badges or match activity filters."""
    db = db_session
    user = readers["executor"]
    peer = _flow(db, readers["viewer"], "Peer")
    _flow(db, user, "Idle")
    mine = _flow(db, user, "Mine")
    _run(db, mine, 1, "SUCCEEDED")
    _run(db, peer, 2, "FAILED")
    observer = Mock(wraps=crud.crud_flow_execution.flow_run_summary)
    monkeypatch.setattr(crud.crud_flow_execution, "flow_run_summary", observer)
    client = _reader(db, user)
    path = "/flows/groups/preset/none/flows"
    page = client.get(path).json()
    rows = {item["name"]: item for item in page["items"]}
    private = rows["Peer"]
    assert private["total_runs"] is private["last_run"] is None
    assert not private["is_shared"] and private["config_revision"]
    assert rows["Idle"]["total_runs"] == 0
    assert peer.id not in observer.call_args.kwargs["flow_ids"]
    group = client.get("/flows/groups?by=preset").json()["items"][0]
    assert group["flows"] == 3 and group["latest_status"] == "SUCCEEDED"
    assert not group["has_shared"] and group["has_unavailable_runs"]
    for filters in (
        {"never_run": "true"},
        {"never_run": "false"},
        {"last_run_before": SINCE.isoformat()},
    ):
        result = client.get("/flows/count", params=filters)
        assert result.json() == {"matched": 1, "total": 3}
    count = client.get(
        "/flows/count", params={"status": "failing", "stats_since": SINCE.isoformat()}
    )
    assert count.json() == {"matched": 0, "total": 3}
    owner = _reader(db, readers["owner"])
    assert (
        owner.get("/flows/groups?by=preset").json()["items"][0]["latest_status"]
        == "FAILED"
    )
    assert owner.get("/flows/count?never_run=false").json()["matched"] == 2
    assert client.get("/flows/count?state=draft").json()["matched"] == 1
    assert client.get("/flows/count?state=enabled").json()["matched"] == 2
    assert client.get("/flows/count?search=Draft").json()["matched"] == 1
    # After an unrestricted read, private history still cannot decorate a group.
    observer.reset_mock()
    item = client.get("/flows/groups?by=pool&search=Peer").json()["items"][0]
    assert item["has_unavailable_runs"] and item["latest_run_at"] is None
    assert item["latest_status"] is None and item["key"] != "shared"
    observer.assert_not_called()


def test_consent(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account setting can grant a teammate run history without Cost."""
    db = db_session
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    account = CRUDBase(models.Account).create(
        db,
        obj_in=dict(organization_name="Example", members_view_others_work=True),
        commit=False,
    )
    viewer = _member(db, account, "viewer")
    flow = _flow(db, _member(db, account, "executor"), "Example")
    run = _run(db, flow, 1, "FAILED")
    assert own_work_user_id(db, viewer) is None
    params = {
        "status": "failing",
        "stats_since": SINCE.isoformat(),
        "include_stats": "true",
    }
    result = _reader(db, viewer).get("/flows/summary", params=params)
    stats = result.json()[0]["execution_stats"]
    assert stats["last_run"]["id"] == str(run.id) and stats["failed"] == 1
    assert stats["cost"] is stats["token_usage"] is None


def test_shared_definition(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sharing a foreign definition never includes its runs, even for an analyst."""
    db = db_session
    account = CRUDBase(models.Account).create(
        db, obj_in=dict(organization_name="Other example"), commit=False
    )
    creator = _member(db, account, "editor")
    shared = _flow(db, creator, "Shared", trigger_event_source="manual")
    _flow(db, creator, "Unlisted")
    run = _run(db, shared, 1, "FAILED")
    monkeypatch.setattr(account_hooks, "extra_visible_ids", lambda *_: [shared.id])
    client = _reader(db, readers["analyst"])
    page = client.get("/flows/summary?include_stats=true&sort=-cost")
    assert page.headers["X-Total-Count"] == "1"
    assert page.json()[0]["name"] == "Shared" and str(run.id) not in page.text
    group = client.get("/flows/groups?by=pool").json()["items"][0]
    assert group["key"] == "shared" and group["has_shared"]
    member = client.get("/flows/groups/pool/shared/flows").json()["items"][0]
    assert member["is_shared"] and member["total_runs"] is member["last_run"] is None
    assert client.get("/flows/count?never_run=true").json() == {
        "matched": 0,
        "total": 1,
    }


def test_run_case_execute_veto(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same executor loses Retry and Stop on both readers after a veto."""
    db = db_session
    reader = readers["executor"]
    flow = _flow(db, reader, "Review")
    thread = str(UUID(int=4))
    stopped = CRUDBase(models.FlowExecution).create(
        db,
        obj_in=dict(
            flow_id=flow.id,
            start_time=SINCE.replace(tzinfo=None),
            status="TIMED_OUT",
            trigger_event_details={
                "type": "implementation_feedback",
                "_resume": {"thread_id": thread},
            },
            result={
                "continuation": {
                    "thread_id": thread,
                    "state": "stopped",
                    "stop_reason": "turn_budget_exhausted",
                }
            },
        ),
        commit=False,
    )
    running = CRUDBase(models.FlowExecution).create(
        db,
        obj_in=dict(
            flow_id=flow.id, start_time=SINCE.replace(tzinfo=None), status="RUNNING"
        ),
        commit=False,
    )
    monkeypatch.setattr(work_cases, "_run_approval_evidence", Mock(return_value=[]))
    client = _reader(db, reader)

    def decision(ctx: Any, action: str, resource: Any) -> account_hooks.Decision:
        """Refuse execution independently of role grants."""
        return account_hooks.Decision(
            "deny" if veto and action == "execute_flows" else "allow"
        )

    monkeypatch.setattr(account_hooks, "_authorizer", decision)
    for veto in (False, True):
        assert permissions.user_holds_permission(db, reader, "execute_flows")
        group = client.get(f"/runs/groups/flow/{flow.id}/runs")
        assert group.status_code == 200
        members = {row["id"]: row for row in group.json()["items"]}
        for run in (stopped, running):
            response = client.get(f"/cases/run/{run.id}")
            assert response.status_code == 200
            for row in (members[str(run.id)], response.json()):
                assert row["status"] == run.status
                if run is stopped:
                    assert row["retry_kind"] == "manual_repair"
                assert row["can_retry"] == (run is stopped and not veto)
                assert row["can_stop"] == (run is running and not veto)


def test_code_run_cannot_be_retried(
    db_session: Session,
    readers: dict[str, models.User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Group and case readers both withhold replay from an otherwise eligible user."""
    reader = readers["executor"]
    flow = _flow(db_session, reader, "Report", agent_type="mcp_code")
    run = CRUDBase(models.FlowExecution).create(
        db_session,
        obj_in=dict(
            flow_id=flow.id,
            start_time=SINCE.replace(tzinfo=None),
            status="FAILED",
            trigger_event_details={
                "_model_routing": {"agent_type": "mcp_code"},
                "_code_flow_revision": 1,
            },
        ),
        commit=False,
    )
    monkeypatch.setattr(work_cases, "_run_approval_evidence", Mock(return_value=[]))
    client = _reader(db_session, reader)
    group = client.get(f"/runs/groups/flow/{flow.id}/runs")
    case = client.get(f"/cases/run/{run.id}")
    assert group.status_code == case.status_code == 200
    for row in (group.json()["items"][0], case.json()):
        assert row["retry_kind"] == "blocked"
        assert not row["can_retry"]
