"""Access to execution statistics on both Flow lists."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import flows
from preloop.models import crud, models, schemas
from preloop.plugins import account_hooks
from preloop.utils import permissions


def _reader(db: Session, user: models.User) -> TestClient:
    """Use the list routes and their response validators without app startup."""
    app = FastAPI()
    app.include_router(flows.router)
    app.dependency_overrides[flows.get_db] = lambda: db
    app.dependency_overrides[flows.get_current_active_user] = lambda: user
    return TestClient(app)


def _flow(db: Session, user: models.User, name: str) -> models.Flow:
    """Create ordinary list metadata without dispatching work."""
    return crud.crud_flow.create(
        db,
        account_id=user.account_id,
        flow_in=schemas.FlowCreate(
            name=name,
            prompt_template="Example",
            trigger_event_source="manual",
            trigger_event_types=[],
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=user.account_id,
        ),
    )


@pytest.mark.parametrize("access", ["oss", "owner", "viewer", "veto", "oss_veto"])
def test_flow_list_usage(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """Require both grants for window and lifetime usage, even on empty rows."""
    user, other = test_viewer_user, test_user
    if access in {"owner", "veto"}:
        user, other = other, user
    if not access.startswith("oss"):
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    else:
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    assert has_permission(user, "view_flows", db_session)
    assert has_permission(user, "view_cost", db_session) == (access != "viewer")
    if access.endswith("veto"):
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    allowed = access in {"oss", "owner"}
    assert (
        flows.work_selection.holds_permission(db_session, user, "view_cost") == allowed
    )
    measured = _flow(db_session, user, "Measured")
    empty = _flow(db_session, user, "Empty")
    shared = _flow(db_session, other, "Shared")
    _flow(db_session, other, "Private")
    monkeypatch.setattr(account_hooks, "extra_visible_ids", lambda *_: [shared.id])
    since = datetime(2026, 1, 1, tzinfo=UTC)
    run = {"id": str(uuid4()), "status": "SUCCEEDED", "start_time": since.isoformat()}
    usage = {"total_tokens": 15, "prompt_tokens": 10, "completion_tokens": 5}
    stats = Mock(
        return_value=[
            SimpleNamespace(
                flow_id=measured.id,
                total_execs=3,
                running_execs=0,
                last_seen_at=since,
                last_run_at=since,
                runs=2,
                failed=1,
                estimated_cost=1.25,
                unpriced_requests=2,
                window_unpriced_requests=1,
                cost=0.0,
                token_usage=usage,
            )
        ]
    )
    executions = flows.crud_flow_execution
    monkeypatch.setattr(executions, "get_execution_stats_for_flows", stats)
    latest = Mock(return_value={str(measured.id): run})
    holds = Mock(wraps=executions.active_holds)
    monkeypatch.setattr(executions, "get_last_runs_for_flows", latest)
    monkeypatch.setattr(executions, "active_holds", holds)
    client = _reader(db_session, user)
    for path in ("/flows", "/flows/summary"):
        for window in (False, True):
            params = {"include_stats": "true"} if path.endswith("summary") else {}
            if window:
                params["stats_since"] = since.isoformat()
            lifetime = not window or path == "/flows"
            stats.return_value[0].estimated_cost = 1.25 if lifetime else None
            stats.return_value[0].cost = 0.0 if lifetime else 0.75
            response = client.get(path, params=params)
            assert response.status_code == 200
            assert response.headers["X-Total-Count"] == "3"
            rows = {row["name"]: row["execution_stats"] for row in response.json()}
            assert set(rows) == {"Measured", "Empty", "Shared"}
            assert set(stats.call_args.args[1]) == {measured.id, empty.id}
            assert latest.call_args.args[1] == stats.call_args.args[1]
            assert holds.call_args.kwargs["flow_ids"] == stats.call_args.args[1]
            row = rows["Measured"]
            assert row["total_execs"] == 3 and row["last_run"] == run
            assert row["estimated_cost"] == (1.25 if allowed and lifetime else None)
            assert row["unpriced_requests"] == (2 if allowed and lifetime else None)
            assert row["token_usage"] == (usage if allowed else None)
            if window:
                assert row["window_unpriced_requests"] == (1 if allowed else None)
                assert row["runs"] == 2 and row["failed"] == 1
                assert row["cost"] == (stats.return_value[0].cost if allowed else None)
            else:
                assert "cost" not in row and "window_unpriced_requests" not in row
            assert stats.call_args.kwargs["include_lifetime_usage"] == (
                allowed and lifetime
            )
            assert rows["Empty"]["total_execs"] == 0
            assert "total_execs" not in rows["Shared"]
            for name in ("Empty", "Shared"):
                assert rows[name]["token_usage"] is None
                assert rows[name]["estimated_cost"] is None
                assert rows[name]["unpriced_requests"] is None
                if window:
                    assert rows[name]["since"] == since.isoformat()
                    assert rows[name]["runs"] == rows[name]["failed"] == 0
                    assert rows[name]["cost"] is None
                    assert rows[name]["window_unpriced_requests"] is None
                else:
                    assert "since" not in rows[name]

    count = client.get("/flows/summary?sort=-runs&limit=0")
    assert count.headers["X-Total-Count"] == "3"
    assert count.json() == []
    selector = client.get("/flows/summary?sort=flow&limit=1")
    assert selector.headers["X-Total-Count"] == "3"
    assert selector.json()[0]["name"] == "Empty"
    assert selector.json()[0]["execution_stats"] is None
    assert stats.call_count == latest.call_count == holds.call_count == 4
    if allowed:
        assert client.get("/flows/summary?sort=-cost&sort=tokens").status_code == 200
    else:
        select = Mock(side_effect=AssertionError("Selection preceded authorization"))
        monkeypatch.setattr(flows, "flow_catalogue", select)
        monkeypatch.setattr(flows, "_page_viewable_flows", select)
        for query in ("sort=flow&sort=-cost&limit=0", "sort=tokens&include_stats=true"):
            response = client.get("/flows/summary?" + query)
            assert response.status_code == 403
            assert response.json()["detail"] == "Cost access required"
        select.assert_not_called()


def test_flow_list_rechecks_authority(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read current authority on each request, including ordinary flow denial."""
    client = _reader(db_session, test_user)
    flow = _flow(db_session, test_user, "Example")
    # A measured zero subtotal must disappear and return with the grant.
    stats = SimpleNamespace(
        flow_id=flow.id,
        total_execs=1,
        running_execs=0,
        last_seen_at=None,
        estimated_cost=0.0,
        unpriced_requests=1,
    )
    monkeypatch.setattr(
        flows.crud_flow_execution,
        "get_execution_stats_for_flows",
        Mock(return_value=[stats]),
    )
    denied: str = ""
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda ctx, action, resource: account_hooks.Decision(
            "deny" if action == denied else "allow"
        ),
    )
    for action_name, expected in [("", 0.0), ("view_cost", None), ("", 0.0)]:
        denied = action_name
        response = client.get("/flows/summary?include_stats=true")
        row = response.json()[0]["execution_stats"]
        assert row["estimated_cost"] == expected
        assert row["unpriced_requests"] == (None if denied else 1)
    denied = "view_flows"
    for path in ("/flows", "/flows/summary?include_stats=true"):
        assert client.get(path).status_code == 403
