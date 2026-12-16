"""Run projections honor the account authorizer even for a cost-capable role."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow_execution
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins.account_hooks import AuthorizationContext, Decision
from preloop.services import work_selection
from tests.endpoints.test_flow_execution_totals import _create_flow, _gateway_row


@pytest.fixture
def runs(
    db_session: Session, test_user: models.User
) -> tuple[models.FlowExecution, ...]:
    """Two linked attempts with stored and gateway usage, plus an idle flow."""
    flow = _create_flow(db_session, test_user)
    _create_flow(db_session, test_user, name="Idle")
    batch_id = uuid4()
    start = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    root = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            batch_id=batch_id,
            start_time=start,
            status="FAILED",
            total_tokens=15,
            estimated_cost=0.25,
        ),
    )
    child = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            batch_id=batch_id,
            start_time=start,
            status="SUCCEEDED",
            total_tokens=15,
            estimated_cost=0.5,
            tool_calls_count=2,
            retry_of_execution_id=root.id,
            parent_execution_id=root.id,
            root_execution_id=root.id,
            delegation_depth=1,
            trigger_event_details={"_resume": {"resume_root": str(root.id)}},
        ),
    )
    for run in (root, child):
        _gateway_row(db_session, test_user, run.id, run.estimated_cost, flow_id=flow.id)
    return root, child


@pytest.fixture
def deny_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    """Veto only cost at the account boundary."""

    def authorize(context: AuthorizationContext, action: str) -> Decision:
        return Decision("deny" if action == "view_cost" else "allow")

    monkeypatch.setattr(work_selection, "authorize", authorize)


@pytest.mark.parametrize("visible", [False, True])
def test_execution_groups_and_rollups(
    client: TestClient, runs: tuple[models.FlowExecution, ...], visible: bool
) -> None:
    """Group members, batch cells and tree nodes follow their rollups."""
    root, child = runs

    def authorize(context: AuthorizationContext, action: str) -> Decision:
        return Decision("allow" if visible or action != "view_cost" else "deny")

    def read(path: str) -> dict[str, Any]:
        with patch.object(work_selection, "authorize", side_effect=authorize) as check:
            response = client.get("/api/v1/" + path)
        assert response.status_code == 200
        assert [c.args[1] for c in check.call_args_list].count("view_cost") == 1
        result: dict[str, Any] = response.json()
        return result

    batch = read(f"flows/batches/{root.batch_id}/executions")
    tree = read(f"flows/executions/{root.id}/tree")
    for result, cost, tokens in ((batch, 0.75, 30), (tree, 0.5, 15)):
        rollup = result["rollup"]
        assert rollup["total_tool_calls"] == 2
        assert rollup["total_tokens"] == (tokens if visible else None)
        assert rollup["total_estimated_cost"] == (cost if visible else None)
    for row in [tree["execution"], *tree["executions"], *batch["executions"]]:
        assert row["total_tokens"] == (15 if visible else None)
        expected = 0.25 if row["id"] == str(root.id) else 0.5
        assert row["estimated_cost"] == (expected if visible else None)

    group = read("runs/groups?by=flow")["items"][0]
    assert group["runs"] == 2
    assert group["estimated_cost_usd"] == (0.75 if visible else None)
    assert group["priced_runs"] == (2 if visible else None)
    members = read(f"runs/groups/flow/{root.flow_id}/runs")["items"]
    repair = next(row for row in members if row["id"] == str(child.id))
    assert repair["resume_of"] == str(root.id)
    assert repair["estimated_cost_usd"] == (0.5 if visible else None)
    assert bool(repair["token_usage"]) is visible
    assert bool(repair["cost_priced_at"]) is visible
    assert bool(repair["resume_totals"]) is visible


def test_usage_only_reads_and_sorts_require_cost(
    client: TestClient, runs: tuple[models.FlowExecution, ...], deny_cost: None
) -> None:
    """A second endpoint or ordering by a hidden value cannot reveal usage."""
    root, _ = runs
    for path in (
        f"flows/executions/{root.id}/metrics",
        f"flows/{root.flow_id}/gateway-usage/summary",
        f"flows/{root.flow_id}/review-cost",
        "flows/summary?sort=flow&sort=-cost",
        "flows/summary?sort=tokens",
        f"runs/groups/flow/{root.flow_id}/runs?sort=status,-tokens-cached",
        f"runs/groups/flow/{root.flow_id}/runs?sort=cost",
    ):
        assert client.get("/api/v1/" + path).status_code == 403, path
    assert client.get(f"/api/v1/flows/executions/{uuid4()}/metrics").status_code == 404


def test_run_case_and_repair_hide_estimates(
    client: TestClient, runs: tuple[models.FlowExecution, ...], deny_cost: None
) -> None:
    """Keep lineage and recovery available, including after a cost denial."""
    root, child = runs
    with patch(
        "preloop.services.execution_metrics.ExecutionMetricsService.get_execution_metrics"
    ) as metrics:
        case = client.get(f"/api/v1/cases/run/{child.id}").json()
    assert len(case["attempts"]) == 2
    assert all(row["estimated_cost"] is None for row in case["attempts"])
    assert case["cost"] is None
    metrics.assert_not_called()
    preview = client.post(f"/api/v1/flows/executions/{root.id}/repair-preview", json={})
    assert preview.status_code == 200
    assert preview.json()["estimated_cost"] is None
    assert "access" in preview.json()["cost_basis"]


def test_stopped_tree_cost_is_hidden_in_both_copies(
    client: TestClient, runs: tuple[models.FlowExecution, ...], db_session: Session
) -> None:
    """Keep stop coverage without disclosing costs through its milestone."""
    root, child = runs
    coverage = {
        "own_cost_usd": 0.25,
        "tree_cost_usd": 0.75,
        "children": [{"execution_id": str(child.id), "cost_usd": 0.5}],
        "children_total": 1,
    }
    crud_flow_execution.record_stop_coverage(
        db_session, execution_id=root.id, coverage=coverage
    )
    crud_flow_execution.append_log(
        db_session,
        str(root.id),
        {
            "type": "milestone",
            "message": "Stopped with one child; tree cost $0.7500",
            "metadata": {"milestone": "tree_stopped", "_stop_coverage": coverage},
        },
    )
    path = f"/api/v1/flows/executions/{root.id}"
    with patch.object(work_selection, "holds_permission", return_value=False):
        details = client.get(path).json()["trigger_event_details"]
        log = client.get(f"{path}/logs").json()["logs"][0]["payload"]
    assert (
        details["_stop_coverage"]
        == log["_stop_coverage"]
        == {
            "children": [{"execution_id": str(child.id)}],
            "children_total": 1,
        }
    )
    assert log["message"] == "Stopped with one child"
    assert (
        client.get(path).json()["trigger_event_details"]["_stop_coverage"] == coverage
    )


def test_child_resume_retains_outcomes_without_usage(
    client: TestClient, runs: tuple[models.FlowExecution, ...], db_session: Session
) -> None:
    """A resumed parent's trigger contains a copy of each child's usage."""
    root, child = runs
    metadata = {
        "preloop.ai/kind": "delegation_task",
        "preloop.ai/status": "SUCCEEDED",
        "preloop.ai/cost": 0.5,
        "preloop.ai/tokens": 15,
    }
    prompt = "| child | SUCCEEDED | $0.5000 |"
    details = {
        "_children": {"history": []},
        "_children_prompt": prompt,
        "payload": {"children": {str(child.id): {"metadata": metadata}}},
    }
    crud_flow_execution.update(
        db_session,
        db_obj=root,
        obj_in={
            "trigger_event_details": details,
            "resolved_input_prompt": f"Continue.\n\n{prompt}",
        },
    )
    path = f"/api/v1/flows/executions/{root.id}"
    with patch.object(work_selection, "holds_permission", return_value=False):
        limited = client.get(path).json()
    trigger = limited["trigger_event_details"]
    assert trigger["payload"]["children"][str(child.id)]["metadata"] == {
        "preloop.ai/kind": "delegation_task",
        "preloop.ai/status": "SUCCEEDED",
    }
    assert "_children_prompt" not in trigger
    assert "Continue." in limited["resolved_input_prompt"]
    assert prompt not in limited["resolved_input_prompt"]
    assert client.get(path).json()["trigger_event_details"] == details


@pytest.mark.parametrize("windowed", [False, True])
def test_flow_catalogues_hide_usage(
    client: TestClient,
    runs: tuple[models.FlowExecution, ...],
    deny_cost: None,
    windowed: bool,
) -> None:
    """Keep counts for active and idle flows, and omit unrequested fields."""
    start = datetime.now(UTC) - timedelta(days=1)
    params = {"stats_since": start.isoformat()} if windowed else {}
    for path in ("flows", "flows/summary"):
        if path == "flows/summary":
            params["include_stats"] = "true"
        response = client.get("/api/v1/" + path, params=params)
        assert response.status_code == 200
        stats = [row["execution_stats"] for row in response.json()]
        assert sorted(row["total_execs"] for row in stats) == [0, 2]
        for row in stats:
            assert row["estimated_cost"] is row["token_usage"] is None
            if windowed:
                assert row["cost"] is None
            else:
                assert "cost" not in row


def _gateway_event() -> dict[str, Any]:
    """Synthetic metering at the call level and inside a provider reply."""
    return {
        "type": "model_gateway_call",
        "payload": {
            "model_alias": "example",
            "total_tokens": 15,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cache_read_input_tokens": 5,
            "estimated_cost": 0.25,
            "budget": {"remaining": 1.0},
            "request": {"max_tokens": 40},
            "tool_activity": [{"arguments": {"cost": "unit price"}}],
            "response": {"text": "OK", "usage": {"total_tokens": 15}},
            "stream_events": [
                {"data": {"delta": {"text": "OK"}, "usage": {"output_tokens": 5}}}
            ],
        },
    }


def test_run_events_hide_metering_without_changing_evidence(
    client: TestClient, runs: tuple[models.FlowExecution, ...], db_session: Session
) -> None:
    """Gateway pages, single calls and persisted logs share one boundary."""
    from preloop.models.crud import crud_flow_execution_log

    root, _ = runs
    event = crud_flow_execution_log.append_log(
        db_session, str(root.id), _gateway_event()
    )
    path = f"/api/v1/flows/executions/{root.id}"
    with patch.object(work_selection, "holds_permission", return_value=False):
        for suffix in ("logs", "gateway-events", "gateway-events?metadata_only=true"):
            payload = client.get(f"{path}/{suffix}").json()["logs"][0]["payload"]
            assert payload["model_alias"] == "example"
            if "metadata_only" in suffix:
                assert {"request", "response", "tool_activity"}.isdisjoint(payload)
            else:
                assert payload["request"]["max_tokens"] == 40
                assert (
                    payload["tool_activity"]
                    == _gateway_event()["payload"]["tool_activity"]
                )
            assert not any("tokens" in key for key in payload)
            assert "estimated_cost" not in payload and "budget" not in payload
        detail = f"{path}/gateway-events/{event.id}"
        call = client.get(detail).json()["payload"]
        assert call["response"] == {"text": "OK"}
        assert call["stream_events"] == [{"data": {"delta": {"text": "OK"}}}]
    original = client.get(detail).json()["payload"]
    assert original["estimated_cost"] == 0.25
    assert original["response"]["usage"]["total_tokens"] == 15


@pytest.mark.asyncio
async def test_live_run_usage_is_projected_per_connection(
    monkeypatch: pytest.MonkeyPatch, test_user: models.User, db_session: Session
) -> None:
    """A socket without cost access cannot see metering on a shared event."""
    from preloop.api.endpoints import websockets
    from preloop.services.websocket_manager import WebSocketManager

    manager = WebSocketManager()
    monkeypatch.setattr(websockets, "manager", manager)

    async def lookup(check: Callable[[Session], bool]) -> bool:
        return check(db_session)

    monkeypatch.setattr(websockets, "run_db_async", lookup)
    sockets = {key: AsyncMock() for key in ("limited", "full", "pending")}
    for key, socket in sockets.items():
        manager.active_connections[key] = socket
        manager.connection_accounts[key] = str(test_user.account_id)
    with patch.object(work_selection, "holds_permission", return_value=False):
        await websockets._set_topic_visibility("limited", test_user)
    await websockets._set_topic_visibility("full", test_user)
    for event in (
        _gateway_event(),
        {"type": "token_usage_update", "payload": {"total_tokens": 15}},
        {"type": "budget_health_updated", "payload": {"estimated_cost": 0.25}},
    ):
        await manager.broadcast_json(event, account_id=str(test_user.account_id))
        assert json.loads(sockets["full"].send_text.await_args.args[0]) == event
        for key in ("limited", "pending"):
            sent = json.loads(sockets[key].send_text.await_args.args[0])
            assert "total_tokens" not in sent["payload"]
            assert "estimated_cost" not in sent["payload"]
            if event["type"] == "model_gateway_call":
                assert sent["payload"]["response"] == {"text": "OK"}
    # Re-checking the same socket must withhold metering even while the
    # other topic permissions are being resolved.
    seen: list[bool] = []

    async def restrict(check: Callable[[Session], bool]) -> bool:
        seen.append(manager.cost_visibility.get("full", False))
        return False

    monkeypatch.setattr(websockets, "run_db_async", restrict)
    await websockets._set_topic_visibility("full", test_user)
    await manager.broadcast_json(_gateway_event(), account_id=str(test_user.account_id))
    hidden = json.loads(sockets["full"].send_text.await_args.args[0])
    assert "estimated_cost" not in hidden["payload"]
    assert "total_tokens" not in hidden["payload"]
    assert seen and not any(seen)
    assert not manager.approval_visibility["full"]
    manager.disconnect("full")
    assert "full" not in manager.cost_visibility


@pytest.mark.asyncio
@pytest.mark.parametrize("visible", [False, True])
async def test_execution_socket_projects_usage_once_on_connect(
    runs: tuple[models.FlowExecution, ...],
    db_session: Session,
    test_user: models.User,
    visible: bool,
) -> None:
    """The direct execution subscription preserves sequencing for both roles."""
    from preloop.api.endpoints import websockets
    from tests.endpoints.test_websocket_command_auth import _ws_env

    socket = AsyncMock(
        scope={"state": {"user": test_user}}, headers={}, query_params={}
    )
    with (
        _ws_env(db_session, test_user),
        patch.object(work_selection, "holds_permission", return_value=visible) as check,
    ):
        subscribe = websockets.EventBus().nc.subscribe

        async def send_updates() -> None:
            """Deliver synthetic updates after the initial snapshot."""
            callback = subscribe.await_args.kwargs["cb"]
            for seq in (1, 2):
                event = {**_gateway_event(), "seq": seq}
                await callback(SimpleNamespace(data=json.dumps(event).encode()))
            raise WebSocketDisconnect()

        socket.receive_json.side_effect = send_updates
        await websockets.flow_execution_websocket(socket, runs[0].id)
        check.assert_called_once_with(db_session, test_user, "view_cost")
    sent = [call.args[0] for call in socket.send_json.await_args_list]
    updates = [event for event in sent if event.get("type") == "model_gateway_call"]
    assert [event["seq"] for event in updates] == [1, 2]
    for event in updates:
        assert ("estimated_cost" in event["payload"]) is visible
        assert ("total_tokens" in event["payload"]) is visible
