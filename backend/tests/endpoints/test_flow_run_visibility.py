"""A visible flow definition does not by itself grant access to its runs."""

from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows
from preloop.models import crud, models, schemas
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.event import FLOW_COMMIT_SKIP_EVENT
from preloop.plugins import account_hooks
from preloop.utils import permissions

SINCE = datetime(2026, 1, 1, tzinfo=UTC)


def _members(
    db: Session, role: str, *, shared: bool = False
) -> tuple[models.User, models.User]:
    """Give two passwordless readers the specified system role in one account."""
    account = crud.crud_account.create(
        db,
        obj_in=dict(organization_name="Example", members_view_others_work=shared),
        commit=False,
    )
    grant = crud.crud_role.get_by_name(db, name=role)
    assert grant is not None

    def member(name: str) -> models.User:
        """Bind only the requested role to this synthetic reader."""
        user = CRUDBase(models.User).create(
            db,
            obj_in=dict(
                username=name, email=f"{name}@example.com", account_id=account.id
            ),
            commit=False,
        )
        crud.crud_user_role.create(
            db, obj_in=dict(user_id=user.id, role_id=grant.id), commit=False
        )
        return user

    return member("reader"), member("peer")


def _client(
    db: Session, user: models.User, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    """Use the seeded permission resolver and real GET response validators."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert permissions.user_holds_permission(db, user, "view_flows")
    app = FastAPI()
    app.include_router(flows.router)
    app.dependency_overrides[flows.get_db] = lambda: db
    app.dependency_overrides[flows.get_current_actor] = lambda: user
    app.dependency_overrides[flows.get_current_active_user] = lambda: user
    return TestClient(app)


def _history(
    db: Session, creator: models.User, *, busy: bool = False
) -> tuple[UUID, UUID]:
    """Record two executions, one receipt and a duplicate-commit skip."""
    flow = CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            account_id=creator.account_id,
            created_by_user_id=creator.id,
            name=creator.username,
            prompt_template="Example",
            agent_config={},
            is_enabled=True,
            config_revision=7,
        ),
        commit=False,
    )
    for index, status in enumerate(("SUCCEEDED", "RUNNING" if busy else "FAILED")):
        run = flows.crud_flow_execution.create(
            db,
            schemas.FlowExecutionCreate.model_validate(
                dict(
                    flow_id=flow.id,
                    status=status,
                    start_time=SINCE + timedelta(hours=index + 1),
                )
            ),
        )
    crud.crud_api_usage.create(
        db,
        obj_in=dict(
            account_id=creator.account_id,
            flow_id=flow.id,
            flow_execution_id=run.id,
            action_type="model_gateway",
            endpoint="/example",
            method="POST",
            status_code=200,
            duration=0.1,
            prompt_tokens=7,
            completion_tokens=4,
            total_tokens=11,
            estimated_cost=1.75,
        ),
        commit=False,
    )
    crud.crud_event.log_event(
        db,
        event_type=FLOW_COMMIT_SKIP_EVENT,
        account_id=creator.account_id,
        event_data={
            "flow_id": str(flow.id),
            "reason": "execution_already_exists_for_commit",
            "commit_sha": "abc123",
            "existing_execution_id": str(run.id),
            "existing_execution_url": f"/console/flows/executions/{run.id}",
            "existing_status": run.status,
        },
        commit=False,
    )
    return flow.id, cast(UUID, run.id)


@pytest.mark.parametrize("role", ["executor", "viewer"])
def test_private_peer_detail(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """The definition stays readable while the execution list and detail hide work."""
    db = db_session
    reader, peer = _members(db, role)
    flow_id, run_id = _history(db, peer)
    client = _client(db, reader, monkeypatch)
    runs = client.get("/flows/executions", params={"flow_id": str(flow_id)})
    assert runs.status_code == 200 and runs.json() == []
    assert runs.headers["X-Total-Count"] == "0"
    assert client.get(f"/flows/executions/{run_id}").status_code == 404

    # Keep the same ORM row alive across readers to catch stale projections.
    row = crud.crud_flow.get(db, id=flow_id, account_id=reader.account_id)
    assert row is not None
    own = _client(db, peer, monkeypatch).get(f"/flows/{flow_id}").json()
    assert own["execution_stats"]["total_execs"] == 2
    assert own["recent_commit_trigger_skips"][0]["existing_execution_id"] == str(run_id)
    stats = Mock(wraps=flows.crud_flow_execution.get_execution_stats_for_flows)
    skips = Mock(wraps=crud.crud_event.recent_flow_commit_skips)
    monkeypatch.setattr(
        flows.crud_flow_execution, "get_execution_stats_for_flows", stats
    )
    monkeypatch.setattr(crud.crud_event, "recent_flow_commit_skips", skips)
    response = client.get(f"/flows/{flow_id}")
    assert response.status_code == 200 and response.headers["etag"] == '"7"'
    body = response.json()
    assert body["name"] == peer.username and body["revision"] == 7
    assert (body["recent_commit_trigger_skips"], body["execution_stats"]) == ([], None)
    stats.assert_not_called()
    skips.assert_not_called()


@pytest.mark.parametrize(
    ("role", "shared", "own", "veto", "priced"),
    [
        ("executor", False, True, "", True),
        ("executor", False, True, "view_cost", False),
        ("viewer", True, False, "", False),
        ("analyst", False, False, "", True),
    ],
)
def test_visible_history(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    shared: bool,
    own: bool,
    veto: str,
    priced: bool,
) -> None:
    """Ownership, sharing and an explicit work grant preserve counts without Cost."""
    db = db_session
    reader, peer = _members(db, role, shared=shared)
    flow_id, run_id = _history(db, reader if own else peer, busy=True)
    client = _client(db, reader, monkeypatch)
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == veto else "allow"
        ),
    )
    body = client.get(f"/flows/{flow_id}").json()
    assert body["recent_commit_trigger_skips"][0]["existing_execution_id"] == str(
        run_id
    )
    for result in (body, client.get("/flows/summary?include_stats=true").json()[0]):
        stats = result["execution_stats"]
        assert stats["total_execs"] == 2 and stats["running_execs"] == 1
        assert stats["last_seen_at"]
        assert stats["estimated_cost"] == (1.75 if priced else None)
        if priced:
            assert stats["token_usage"]["total_tokens"] == 11
        else:
            assert stats["token_usage"] is None
    stats_read = Mock()
    monkeypatch.setattr(
        flows.crud_flow_execution, "get_execution_stats_for_flows", stats_read
    )
    for action, expected in (("resource:view", 404), ("view_flows", 403)):
        veto = action
        assert client.get(f"/flows/{flow_id}").status_code == expected
    stats_read.assert_not_called()


@pytest.mark.parametrize("path", ["/flows", "/flows/summary"])
def test_private_peer_catalogue(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Keep local definitions but never read peer totals, last runs or holds."""
    db = db_session
    reader, peer = _members(db, "executor")
    mine, _ = _history(db, reader, busy=True)
    theirs, _ = _history(db, peer)
    client = _client(db, reader, monkeypatch)
    executions = flows.crud_flow_execution
    stats = Mock(wraps=executions.get_execution_stats_for_flows)
    latest = Mock(wraps=executions.get_last_runs_for_flows)
    holds = Mock(wraps=executions.active_holds)
    monkeypatch.setattr(executions, "get_execution_stats_for_flows", stats)
    monkeypatch.setattr(executions, "get_last_runs_for_flows", latest)
    monkeypatch.setattr(executions, "active_holds", holds)
    params = {"stats_since": SINCE.isoformat(), "include_stats": "true"}
    result = client.get(path, params=params)
    assert result.headers["X-Total-Count"] == "2"
    rows = {row["id"]: row for row in result.json()}
    assert rows[str(theirs)]["execution_stats"] is None
    assert rows[str(mine)]["execution_stats"]["runs"] == 2
    assert rows[str(mine)]["execution_stats"]["cost"] == 1.75
    assert stats.call_args.args[1] == latest.call_args.args[1] == [mine]
    assert holds.call_args.kwargs["flow_ids"] == [mine]


def test_private_peer_selection(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ranking, status and count-only queries must ignore hidden history."""
    db = db_session
    reader, peer = _members(db, "executor")
    _history(db, peer)
    CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            account_id=reader.account_id,
            created_by_user_id=reader.id,
            name="First",
            prompt_template="Example",
            agent_config={},
        ),
        commit=False,
    )
    client = _client(db, reader, monkeypatch)
    path = "/flows/summary"
    keys = ("runs", "failed", "last_run", "cost", "tokens")
    first = {}
    for key in keys:
        page = client.get(
            path,
            params={
                "stats_since": SINCE.isoformat(),
                "sort": [f"-{key}", "flow"],
                "limit": 1,
            },
        )
        assert page.headers["X-Total-Count"] == "2"
        first[key] = page.json()[0]["name"]
    counts = {}
    for query in ("status=failing", "status=draft", "search=draft"):
        page = client.get(f"{path}?{query}&limit=0&stats_since=2026-01-01T00:00:00Z")
        counts[query] = page.headers["X-Total-Count"]
    assert first == dict.fromkeys(keys, "First")
    # An unreadable history cannot establish that the Flow has never run.
    assert counts == {"status=failing": "0", "status=draft": "1", "search=draft": "1"}


def test_hidden_history_reads_nothing(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No eligible IDs means no lookups, even for an unowned flow or a reused row."""
    db = db_session
    reader, peer = _members(db, "executor")
    flow_id, _ = _history(db, peer)
    row = crud.crud_flow.get(db, id=flow_id, account_id=reader.account_id)
    assert row is not None
    _client(db, peer, monkeypatch).get(f"/flows/{flow_id}")
    assert getattr(row, "recent_commit_trigger_skips", [])
    CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            account_id=reader.account_id,
            name="Unassigned",
            prompt_template="Example",
            agent_config={},
        ),
        commit=False,
    )
    client = _client(db, reader, monkeypatch)
    hidden = Mock(side_effect=AssertionError("Read of private work"))
    for name in (
        "get_execution_stats_for_flows",
        "get_last_runs_for_flows",
        "active_holds",
    ):
        monkeypatch.setattr(flows.crud_flow_execution, name, hidden)
    monkeypatch.setattr(crud.crud_event, "recent_flow_commit_skips", hidden)
    listing = client.get("/flows").json()
    assert len(listing) == 2
    for item in listing:
        assert (
            item["execution_stats"] is None
            and item["recent_commit_trigger_skips"] == []
        )
    hidden.assert_not_called()


def test_summary_authorizes_before_ranking(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An independent resource refusal also precedes both sorting aggregates."""
    db = db_session
    reader, peer = _members(db, "analyst")
    mine, _ = _history(db, reader)
    theirs, _ = _history(db, peer)
    client = _client(db, reader, monkeypatch)
    checked: set[UUID] = set()

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: models.Flow
    ) -> account_hooks.Decision:
        """Deny a single flow even with a grant to read peer executions."""
        if action == "resource:view":
            checked.add(resource.id)
            if resource.id == theirs:
                return account_hooks.Decision("deny")
        return account_hooks.Decision("allow")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    matching_ids = flows.FlowListQuery.matching_ids

    def observe(
        query: flows.FlowListQuery,
        db: Session,
        *,
        visible: list[UUID],
        ordered: bool = False,
    ) -> list[UUID]:
        """Check the inputs to the real SQL selection."""
        assert checked == {mine, theirs}
        assert visible == [mine] and ordered
        return matching_ids(query, db, visible=visible, ordered=ordered)

    monkeypatch.setattr(flows.FlowListQuery, "matching_ids", observe)
    result = client.get(
        "/flows/summary",
        params={
            "sort": ["-runs", "-cost"],
            "include_stats": "true",
            "stats_since": SINCE.isoformat(),
        },
    )
    assert result.headers["X-Total-Count"] == "1"
    assert result.json()[0]["id"] == str(mine)
    assert result.json()[0]["execution_stats"]["runs"] == 2


def test_lifecycle_follows_the_run_and_the_flow(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The snapshot is readable exactly when the run is."""
    from preloop.api.endpoints import websockets
    from preloop.plugins import account_hooks

    db = db_session
    reader, peer = _members(db, "executor")
    _, run_id = _history(db, peer)
    path = f"/flow-executions/{run_id}/lifecycle"

    def status(user: models.User) -> int:
        client = _client(db, user, monkeypatch)
        client.app.include_router(websockets.router)  # type: ignore[attr-defined]
        return client.get(path).status_code

    assert (status(peer), status(reader)) == (200, 404)
    account = crud.crud_account.get(db, id=reader.account_id)
    assert account is not None
    account.members_view_others_work = True
    db.flush()
    assert status(reader) == 200
    monkeypatch.setattr(
        account_hooks,
        "filter_viewable",
        lambda db, user, kind, rows: [] if user.id == reader.id else list(rows),
    )
    assert (status(peer), status(reader)) == (200, 404)
