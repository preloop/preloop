"""Run projections honor the account authorizer even for a cost-capable role."""

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import delivery_reports, flows
from preloop.cra.evidence_pack import results_bind_content
from preloop.models import crud, models, schemas
from preloop.models.crud import console_preference, crud_flow_execution
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.plugins import account_hooks
from preloop.plugins.account_hooks import AuthorizationContext, Decision
from preloop.schemas.auth import TokenData
from preloop.services import db_executor, websocket_manager, work_selection
from preloop.services.execution_event_cost import ExecutionRecipient
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.delivery_report import finalize_delivery_report
from preloop.services.flow_result_schema import validate_result_document
from preloop.services.review_completion_evidence import result_sha256
from preloop.utils import permissions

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
        assert rollup.get("total_tokens") == (tokens if visible else None)
        assert rollup.get("total_estimated_cost") == (cost if visible else None)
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
            "pricing_available": True,
            "has_pricing": True,
            "budget_used": 0.25,
            "cost_details": {"amount": 0.25},
            "api_equivalent_cost": 0.25,
            "total_tokens": 15,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cache_read_input_tokens": 5,
            "estimated_cost": 0.25,
            "budget": {"remaining": 1.0},
            "request": {"max_tokens": 40},
            "tool_activity": [{"arguments": {"cost": "unit price"}}],
            "response": {
                "text": "OK",
                "usage": {"total_tokens": 15},
                "choices": [{"delta": {"text": "part", "usage": {"cost": 0}}}],
            },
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
        for suffix in (
            "logs?exclude_model_calls=false",
            "gateway-events",
            "gateway-events?metadata_only=true",
        ):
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
            assert {
                "pricing_available",
                "has_pricing",
                "budget_used",
                "cost_details",
                "api_equivalent_cost",
            }.isdisjoint(payload)
            assert not any("tokens" in key for key in payload)
            assert "estimated_cost" not in payload and "budget" not in payload
        detail = f"{path}/gateway-events/{event.id}"
        call = client.get(detail).json()["payload"]
        assert call["response"] == {
            "text": "OK",
            "choices": [{"delta": {"text": "part"}}],
        }
        assert call["stream_events"] == [{"data": {"delta": {"text": "OK"}}}]
    original = client.get(detail).json()["payload"]
    assert original["estimated_cost"] == 0.25
    assert original["response"] == _gateway_event()["payload"]["response"]


@pytest.mark.asyncio
async def test_live_run_usage_is_projected_per_connection(
    monkeypatch: pytest.MonkeyPatch,
    test_user: models.User,
    realtime_reads: None,
    runs: tuple[models.FlowExecution, ...],
) -> None:
    """Withhold execution content until the new credential is registered."""
    from preloop.api.endpoints import websockets
    from preloop.services.websocket_manager import WebSocketManager

    manager = WebSocketManager()
    monkeypatch.setattr(websockets, "manager", manager)
    account = str(test_user.account_id)
    routing = {"execution_id": str(runs[0].id), "account_id": account}
    sockets = {key: AsyncMock() for key in ("limited", "full", "pending")}
    for key, socket in sockets.items():
        manager.active_connections[key] = socket
        manager.connection_accounts[key] = str(test_user.account_id)

    def veto(context: AuthorizationContext, action: str) -> Decision:
        claims = context.user._auth_token_data
        return Decision(
            "deny"
            if action == "view_cost" and claims.claims.get("limited")
            else "allow"
        )

    monkeypatch.setattr(work_selection, "authorize", veto)
    for name in ("limited", "full"):
        claims = TokenData(
            sub=str(test_user.id),
            gen=test_user.auth_generation,
            claims={"limited": name == "limited"},
        )
        monkeypatch.setattr(test_user, "_auth_token_data", claims, raising=False)
        await websockets._set_topic_visibility(name, test_user)
    for event in (
        _gateway_event(),
        {"type": "token_usage_update", "payload": {"total_tokens": 15}},
        {"type": "budget_health_updated", "payload": {"estimated_cost": 0.25}},
    ):
        event.update(routing)
        await manager.broadcast_json(event, account_id=account)
        assert json.loads(sockets["full"].send_text.await_args.args[0]) == event
        sockets["pending"].send_text.assert_not_awaited()
        sent = json.loads(sockets["limited"].send_text.await_args.args[0])
        assert "total_tokens" not in sent["payload"]
        assert "estimated_cost" not in sent["payload"]
        if event["type"] == "model_gateway_call":
            assert sent["payload"]["response"] == {
                "text": "OK",
                "choices": [{"delta": {"text": "part"}}],
            }

    async def restrict(check: Any) -> bool:
        assert "full" not in manager.execution_recipients
        return False

    monkeypatch.setattr(websockets, "run_db_async", restrict)
    await websockets._set_topic_visibility("full", test_user)
    assert not manager.approval_visibility["full"]
    manager.disconnect("full")
    assert "full" not in manager.execution_recipients


@pytest.mark.asyncio
@pytest.mark.parametrize("visible", [False, True])
async def test_execution_socket_projects_usage_per_frame(
    realtime_reads: None,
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
        patch.object(
            work_selection,
            "holds_permission",
            side_effect=lambda db, user, action: action != "view_cost" or visible,
        ) as check,
    ):
        subscribe = websockets.EventBus().nc.subscribe

        async def send_updates() -> None:
            """Deliver synthetic updates after the initial snapshot."""
            callback = subscribe.await_args.kwargs["cb"]
            for seq in (1, 2):
                event = {
                    **_gateway_event(),
                    "seq": seq,
                    "account_id": str(test_user.account_id),
                    "execution_id": str(runs[0].id),
                }
                await callback(
                    SimpleNamespace(
                        subject=f"flow-updates.{runs[0].id}",
                        data=json.dumps(event).encode(),
                    )
                )
            raise WebSocketDisconnect()

        socket.receive_json.side_effect = send_updates
        await websockets.flow_execution_websocket(socket, runs[0].id)
        assert [c.args[2] for c in check.call_args_list].count("view_cost") == 2
    sent = [call.args[0] for call in socket.send_json.await_args_list]
    updates = [event for event in sent if event.get("type") == "model_gateway_call"]
    assert [event["seq"] for event in updates] == [1, 2]
    for event in updates:
        assert ("estimated_cost" in event["payload"]) is visible
        assert ("total_tokens" in event["payload"]) is visible


def _run(**fields: object) -> schemas.FlowExecutionCreate:
    """Supply only persisted fields relevant to the projection being checked."""
    return schemas.FlowExecutionCreate.model_validate({"status": "SUCCEEDED", **fields})


def _reader(db: Session, user: models.User) -> TestClient:
    """Exercise the real response validators without starting app services."""
    app = FastAPI()
    app.include_router(flows.router)
    app.include_router(delivery_reports.router)
    app.dependency_overrides[flows.get_db] = lambda: db
    app.dependency_overrides[flows.get_current_actor] = lambda: user
    app.dependency_overrides[flows.get_current_active_user] = lambda: user
    return TestClient(app)


@pytest.mark.parametrize("access", ["viewer", "denied", "owner", "oss"])
def test_execution_cost_projection(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    """Keep usage and lineage, independently checking role and account policy."""
    # Select the edition independently of the installed route wrappers.
    if access != "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    else:
        monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    user, other = test_user, test_viewer_user
    if access in {"viewer", "oss"}:
        user, other = other, user
    assert has_permission(user, "view_flows", db_session)
    assert has_permission(user, "view_cost", db_session) == (access != "viewer")
    if access == "denied":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    flow = _create_flow(db_session, user)
    foreign = crud.crud_flow_execution.create(
        db_session,
        _run(flow_id=_create_flow(db_session, other).id),
    )
    batch = uuid4()
    root = crud.crud_flow_execution.create(
        db_session,
        _run(
            flow_id=flow.id,
            batch_id=batch,
            estimated_cost=0.42,
            tool_calls_count=2,
            trigger_event_details={
                "_stop_coverage": {
                    "own_cost_usd": 0.42,
                    "tree_cost_usd": 0.85,
                    "children": [{"status": "STOPPED", "cost_usd": 0.43}],
                },
                "_children": {},
                "_children_prompt": "Child spend $0.43",
                "payload": {
                    "children": {
                        "task": {
                            "metadata": {
                                "preloop.ai/cost": 0.43,
                                "preloop.ai/tokens": 5,
                            }
                        }
                    }
                },
            },
            resolved_input_prompt="Review. Child spend $0.43",
        ),
    )
    child = crud.crud_flow_execution.create(
        db_session,
        _run(
            flow_id=flow.id,
            batch_id=batch,
            parent_execution_id=root.id,
            root_execution_id=root.id,
            trigger_event_details={"_resume": {"resume_root": str(root.id)}},
            estimated_cost=0.43,
        ),
    )
    _gateway_row(db_session, user, root.id, 0.42, flow.id)
    _gateway_row(db_session, user, child.id, 0.43, flow.id)
    event = crud.crud_flow_execution_log.append_log(
        db_session,
        str(root.id),
        {
            "type": "model_gateway_call",
            "payload": {
                "total_tokens": 15,
                "estimated_cost": 0.42,
                "budget": {"limit_usd": 10},
                "response": {"usage": {"cost": 0.42, "total_tokens": 15}},
                "request": {"tools": [{"name": "cost"}]},
            },
        },
        commit=False,
    )
    db_session.flush()
    visible = access in {"owner", "oss"}
    prefix = "/flows/executions"
    path = f"{prefix}/{root.id}"
    with _reader(db_session, user) as client:
        for suffix in (
            "",
            "/metrics",
            "/tree",
            "/gateway-events",
            "/logs",
            "/result",
            "/routing-receipt",
        ):
            assert client.get(f"{prefix}/{foreign.id}{suffix}").status_code == 404
        page = client.get(prefix)
        assert page.headers["X-Total-Count"] == "2"
        rows = {item["id"]: item for item in page.json()}
        assert set(rows) == {str(root.id), str(child.id)}
        assert rows[str(child.id)]["resume_of"] == str(root.id)
        detail = client.get(path).json()
        for row in (detail, rows[str(root.id)]):
            assert row["tool_calls_count"] == 2
            if visible:
                assert row["token_usage"]["total_tokens"] == row["total_tokens"] == 15
                assert row["resume_totals"]["total_tokens"] == 30
                assert row["resume_totals"]["estimated_cost"] == 0.85
            else:
                assert row["token_usage"] is row["total_tokens"] is None
                assert row["resume_totals"] is None
            assert row.get("cost_withheld", False) == (not visible)
            assert row["estimated_cost"] == (0.42 if visible else None)
            if not visible:
                assert row["cost_priced_at"] is None
        details = detail["trigger_event_details"]
        assert details["_stop_coverage"]["children"][0]["status"] == "STOPPED"
        metadata = details["payload"]["children"]["task"]["metadata"]
        assert metadata.get("preloop.ai/tokens") == (5 if visible else None)
        assert ("preloop.ai/cost" in metadata) == visible
        assert ("0.43" in detail["resolved_input_prompt"]) == visible
        assert ("tree_cost_usd" in details["_stop_coverage"]) == visible
        response = client.get(f"{path}/metrics")
        if visible:
            assert response.status_code == 200
            metrics = response.json()
            assert metrics["token_usage"]["total_tokens"] == 15
            assert metrics["api_requests"] == 1
            assert metrics["estimated_cost"] == 0.42
        else:
            assert response.status_code == 403
            assert set(response.json()) == {"detail"}
        tree = client.get(f"{path}/tree").json()
        matrix = client.get(f"/flows/batches/{batch}/executions").json()
        assert tree["execution"]["estimated_cost"] == (0.42 if visible else None)
        for group, total in ((tree, 0.43), (matrix, 0.85)):
            assert group["rollup"]["completed"] == len(group["executions"]) > 0
            if visible:
                assert group["rollup"]["total_estimated_cost"] == total
            else:
                # The older validator accepts an absent optional number, not null.
                assert "total_estimated_cost" not in group["rollup"]
                assert "total_tokens" not in group["rollup"]
                assert all(row["estimated_cost"] is None for row in group["executions"])
        for surface in (
            "logs?exclude_model_calls=false",
            "gateway-events",
            "gateway-events?metadata_only=true",
            f"gateway-events/{event.id}",
        ):
            body = client.get(f"{path}/{surface}").json()
            payload = (body["logs"][0] if "logs" in body else body)["payload"]
            assert payload.get("total_tokens") == (15 if visible else None)
            assert ("estimated_cost" in payload) == visible
            assert ("budget" in payload) == visible
            if "response" in payload:
                assert payload["response"].get("usage") == (
                    {"total_tokens": 15, "cost": 0.42} if visible else None
                )
                assert payload["request"]["tools"] == [{"name": "cost"}]
    # The projected response must never change the session's stored objects.
    assert root.estimated_cost is not None
    assert root.trigger_event_details["_stop_coverage"]["own_cost_usd"] == 0.42
    assert event.metadata_["estimated_cost"] == 0.42


def test_metrics_without_price_and_after_policy_change(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Distinguish unknown prices from a refusal and keep non-USD limits."""
    from preloop.services import flow_execution_limits as limits
    from preloop.services.execution_metrics import ExecutionMetricsService

    flow = _create_flow(db_session, test_user)
    run = crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id))
    _gateway_row(db_session, test_user, run.id, None, flow.id)
    monkeypatch.setattr(
        limits,
        "describe_execution_limits",
        lambda db, execution: (
            limits.ExecutionLimits(
                max_usd=5,
                max_turns=10,
                sources={"max_usd": "flow", "max_turns": "flow"},
            ),
            limits.ExecutionUsage(
                total_tokens=15, turns=1, api_equivalent_cost_usd=0.25
            ),
        ),
    )
    path = f"/flows/executions/{run.id}"
    with _reader(db_session, test_user) as client:
        for response in [client.get(path), client.get(f"{path}/metrics")]:
            assert response.json()["estimated_cost"] is None
            assert not response.json().get("cost_withheld")
        metrics = client.get(f"{path}/metrics").json()
        assert metrics["limits"]["max_turns"] == 10
        assert metrics["limit_sources"]["max_turns"] == "flow"
        assert metrics["limit_status"]["turns"] == 1
        assert metrics["limit_status"]["total_tokens"] == 15
        with patch.object(
            ExecutionMetricsService,
            "get_execution_metrics",
            side_effect=ValueError("unavailable"),
        ):
            fallback = client.get(f"{path}/metrics").json()
            assert fallback["estimated_cost"] is None
            assert fallback["limit_status"]["estimated_cost_usd"] is None
            assert not fallback["has_pricing"]
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
        assert client.get(path).json()["cost_withheld"] is True
        with patch.object(ExecutionMetricsService, "get_execution_metrics") as read:
            restricted = client.get(f"{path}/metrics")
            assert restricted.status_code == 403
            assert set(restricted.json()) == {"detail"}
            read.assert_not_called()


def test_stored_execution_messages_keep_nonmonetary_fields() -> None:
    """Project metering envelopes and the controller's stop summary only."""
    from preloop.services.execution_visibility import without_event_usage

    event = {
        "type": "token_usage_update",
        "seq": 5,
        "payload": {
            "total_tokens": 35,
            "estimated_cost": 1,
            "pricing_available": True,
            "token_usage": {"cost": 1, "output_tokens": 5},
        },
    }
    assert without_event_usage(event) == {
        "type": "token_usage_update",
        "seq": 5,
        "payload": {},
    }
    event = {
        "type": "milestone",
        "payload": {
            "milestone": "tree_stopped",
            "message": "One stopped; tree cost $1.00",
            "_stop_coverage": {"children": [{"cost_usd": 1, "outcome": "stopped"}]},
        },
    }
    projected = without_event_usage(event)
    assert projected["payload"]["message"] == "One stopped"
    assert projected["payload"]["_stop_coverage"]["children"] == [
        {"outcome": "stopped"}
    ]


def test_unknown_rollup_is_distinct_from_measured_zero(
    db_session: Session,
    test_user: models.User,
) -> None:
    """Do not manufacture a zero for a group without any measured amounts."""
    flow = _create_flow(db_session, test_user)
    parent = crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id))
    batch = uuid4()
    child = crud.crud_flow_execution.create(
        db_session,
        _run(
            flow_id=flow.id,
            batch_id=batch,
            parent_execution_id=parent.id,
            root_execution_id=parent.id,
        ),
    )
    paths = (
        f"/flows/executions/{parent.id}/tree",
        f"/flows/batches/{batch}/executions",
    )
    with _reader(db_session, test_user) as client:
        for amount in (None, 0.0):
            crud.crud_flow_execution.update(
                db_session, child, {"estimated_cost": amount}
            )
            for path in paths:
                group = client.get(path).json()
                assert group["executions"][0]["estimated_cost"] == amount
                if amount is None:
                    assert "total_estimated_cost" not in group["rollup"]
                else:
                    assert group["rollup"]["total_estimated_cost"] == amount


async def _status_reader(
    db_session: Session,
    user: models.User,
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[websocket_manager.WebSocketManager, AsyncMock, str]:
    """Persist the same frame the inert live recipient will receive."""
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
    monkeypatch.setattr(websocket_manager, "get_log_queue", lambda: queue)
    assert await websocket_manager.persist_flow_update(event)
    entry = queue.get_nowait()
    crud.crud_flow_execution_log.append_logs(db_session, [entry])

    manager = websocket_manager.WebSocketManager()
    sink = AsyncMock()
    connection = await manager.connect_with_account(sink, event["account_id"])
    monkeypatch.setattr(
        user,
        "_auth_token_data",
        TokenData(sub=str(user.id), gen=user.auth_generation),
        raising=False,
    )
    manager.execution_recipients[connection] = ExecutionRecipient.from_user(user)
    return manager, sink, str(entry[1]["_persistence_id"])


def _set_cost_access(monkeypatch: pytest.MonkeyPatch, access: str) -> bool:
    """Exercise viewer grants, the independent account veto and OSS access."""
    monkeypatch.setattr(
        permissions,
        "_plugin_require_permission",
        object() if access == "viewer" else None,
    )
    monkeypatch.setattr(
        account_hooks,
        "_authorizer",
        lambda context, action, resource, deny=access == "denied": (
            account_hooks.Decision(
                "deny" if action == "view_cost" and deny else "allow"
            )
        ),
    )
    return access == "oss"


@pytest.mark.asyncio
@pytest.mark.parametrize(("amount", "nested_only"), [(0.5, False), (0.0, True)])
async def test_stored_status_preserves_progress_without_usage(
    client: TestClient,
    runs: tuple[models.FlowExecution, ...],
    db_session: Session,
    amount: float,
    nested_only: bool,
) -> None:
    """Stored results and queued status updates share a reader boundary."""
    from preloop.services.execution_visibility import without_event_usage

    root, child = runs
    fleet = {"flow_name": "Example", "retry_of_execution_id": str(root.id)}
    content = {
        "summary": "Finished",
        "tool_calls": [{"arguments": {"cost": "low", "max_tokens": 40}}],
    }
    result = {
        **content,
        "usage": {"cost": amount, "input_tokens": 10},
        "response": {"text": "OK", "cost_details": {"amount": amount}},
        "pricing_available": True,
        "stream_events": [{"data": {"output_tokens": 5, "cost_usd": amount}}],
    }
    public = {**content, "response": {"text": "OK"}, "stream_events": [{"data": {}}]}
    crud.crud_flow_execution.update(db_session, child, {"result": result})
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
    progress = {"status": "SUCCEEDED", "tool_calls_count": 2, "fleet_context": fleet}
    event: dict[str, Any] = {
        "execution_id": str(child.id),
        "flow_id": str(child.flow_id),
        "type": "status_update",
        "seq": 7,
        "payload": {**progress, "result": result},
    }
    if not nested_only:
        event["payload"].update(
            estimated_cost=amount,
            total_tokens=15,
            token_usage={"input_tokens": 10},
            cost_priced_at="2026-03-10T00:00:00Z",
        )
    source = deepcopy(event)
    with patch.object(websocket_manager, "get_log_queue", return_value=queue):
        assert await websocket_manager.persist_flow_update(event)
    entry = queue.get_nowait()
    crud.crud_flow_execution_log.append_logs(db_session, [entry])
    base = "/api/v1/flows"
    path = f"{base}/executions/{child.id}"
    with patch.object(work_selection, "holds_permission", return_value=False):
        detail = client.get(path).json()
        assert detail["cost_withheld"] and detail["total_tokens"] is None
        assert detail["resume_of"] == str(root.id)
        assert detail["result"] == public
        page = client.get(f"{base}/executions", params={"flow_id": str(child.flow_id)})
        tree = client.get(f"{base}/executions/{root.id}/tree").json()
        batch = client.get(f"{base}/batches/{root.batch_id}/executions").json()
        for rows in (page.json(), tree["executions"], batch["executions"]):
            row = next(item for item in rows if item["id"] == str(child.id))
            assert row["cost_withheld"] and "result" not in row
        log = client.get(f"{path}/logs").json()["logs"][0]
        assert log["type"] == "status_update"
        assert log["execution_id"] == str(child.id)
        assert log["log_id"] == entry[1]["_persistence_id"]
        expected = {**progress, "result": public}
        assert log["payload"] == {**expected, "message": None}
        assert without_event_usage(event) == {**source, "payload": expected}
    assert event == source
    authorized = client.get(path).json()
    assert authorized["estimated_cost"] == 0.5
    assert authorized["result"] == source["payload"]["result"]
    original = client.get(f"{path}/logs").json()["logs"][0]["payload"]
    assert original == {**source["payload"], "message": None}


@pytest.mark.parametrize(
    ("amounts", "expected", "partial"),
    [([0.0], 0.0, False), ([None], None, False), ([0.25, None], 0.25, True)],
)
def test_price_coverage_across_views(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    amounts: list[float | None],
    expected: float | None,
    partial: bool,
) -> None:
    """Distinguish a measured zero, wholly unpriced usage and a subtotal."""
    flow = _create_flow(db_session, test_user)
    run = crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id))
    for amount in amounts:
        _gateway_row(db_session, test_user, run.id, amount, flow.id)
    prefix = "/api/v1/flows/executions"
    for visible in (True, False):
        with patch.object(work_selection, "holds_permission", return_value=visible):
            page = client.get(prefix, params={"flow_id": str(flow.id)})
            detail = client.get(f"{prefix}/{run.id}")
            assert page.status_code == detail.status_code == 200
            assert page.headers["X-Total-Count"] == "1"
            for row in (detail.json(), page.json()[0]):
                assert row["id"] == str(run.id)
                assert row["estimated_cost"] == (expected if visible else None)
                assert row["cost_is_partial"] == (visible and partial)
                assert row.get("cost_withheld", False) != visible


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "amount"), [("SUCCEEDED", 0.42), ("FAILED", 0.0), (None, 0.42)]
)
async def test_stored_and_live_status_cost(
    db_session: Session,
    test_viewer_user: models.User,
    realtime_reads: None,
    monkeypatch: pytest.MonkeyPatch,
    status: str | None,
    amount: float,
) -> None:
    """Compare the same published update across storage and recipient changes."""
    flow = _create_flow(db_session, test_viewer_user)
    parent = crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id))
    run = crud.crud_flow_execution.create(
        db_session,
        _run(
            flow_id=flow.id,
            parent_execution_id=parent.id,
            status="RUNNING" if status else "PARKED",
        ),
    )
    dispatches = 0 if status == "FAILED" else None
    _gateway_row(
        db_session,
        test_viewer_user,
        run.id,
        amount,
        flow.id,
        meta_data={
            "gateway_request_id": "b" * 32,
            "route_snapshot": {"strict": True},
            "transport_attempts": dispatches,
        },
    )
    ordinary = {
        "text": "The cost is an input",
        "cost": "label",
        "invoice_usd": 12,
        "budget": {"hours": 4},
        "data": [{"refund_usd": 3, "usage": "indoor"}],
        "request": {"max_usd": 17, "budget": 4},
        "tool_calls": [{"arguments": {"cost": 23, "usage": {"cost": 2}}}],
        "artifacts": [{"cost": 0.9, "usage": "example"}],
    }
    usage = {"input_tokens": 10, "output_tokens": 5, "cost": str(amount)}
    result = {
        **ordinary,
        "usage": {**usage, "cost": str(amount)},
        "choices": [{"delta": {"usage": {**usage, "total_cost_usd": 0}}}],
        "response": {
            "choices": [{"message": {"text": "OK", "usage": usage}}],
            "stream_events": [
                {"data": {"delta": {"text": "part", "cost_usd": amount}}}
            ],
        },
    }
    public_result = {
        **ordinary,
        "choices": [{"delta": {}}],
        "response": {
            "choices": [{"message": {"text": "OK"}}],
            "stream_events": [{"data": {"delta": {"text": "part"}}}],
        },
    }
    bus = AsyncMock()
    worker = FlowExecutionOrchestrator(db_session, flow.id, {}, bus)
    worker.flow = flow
    monkeypatch.setattr(worker, "execution_log", run)
    schema = {"type": "object", "required": ["invoice_usd"]}
    validation = validate_result_document(result, schema)
    assert validation["valid"]
    worker._result_schema_validation = validation
    worker._store_captured_result(result)
    # A park checkpoint contains only nested metering and no status transition.
    fields = {"total_tokens": 15, "estimated_cost": amount} if status else {}
    await worker._update_execution_log(
        status=status,
        result=result,
        tool_calls_count=2,
        end_time=datetime.now(UTC),
        **fields,
    )
    bus.publish.assert_awaited_once()
    event = json.loads(bus.publish.await_args.args[1])
    original = deepcopy(event)
    payload = original["payload"]
    assert event["type"] == "status_update" and event["seq"] > 0
    assert event["lifecycle_seq"] > 0
    assert payload.get("status") == status
    assert payload["fleet_context"]["parent_execution_id"] == str(parent.id)
    assert payload["result"] == result and payload["tool_calls_count"] == 2
    if status:
        assert payload["estimated_cost"] == amount and payload["total_tokens"] == 15
    else:
        assert not {"estimated_cost", "total_tokens", "status"}.intersection(payload)

    manager, sink, log_id = await _status_reader(
        db_session, test_viewer_user, event, monkeypatch
    )
    path = f"/flows/executions/{run.id}"
    # Receipt reads use a narrow projection. A real request starts with a
    # fresh identity map, even when it follows a receipt on the same run.
    with _reader(db_session, test_viewer_user) as client:
        assert isinstance(client.app, FastAPI)
        client.app.dependency_overrides[flows.get_db] = db_executor.get_db_session
        for count, access in enumerate(("viewer", "denied", "oss"), start=1):
            allowed = _set_cost_access(monkeypatch, access)
            detail = client.get(path).json()
            (stored,) = client.get(f"{path}/logs").json()["logs"]
            await manager.broadcast_json(event, event["account_id"])
            assert sink.send_text.await_count == count
            assert sink.send_text.await_args is not None
            live = json.loads(sink.send_text.await_args.args[0])
            assert stored["log_id"] == log_id
            assert stored["type"] == event["type"]
            assert stored["execution_id"] == event["execution_id"]
            assert detail["estimated_cost"] == (amount if allowed else None)
            assert detail["total_tokens"] == (15 if allowed else None)
            assert detail["tool_calls_count"] == 2
            assert client.get(f"{path}/metrics").status_code == (
                200 if allowed else 403
            )
            receipt_page = client.get(f"{path}/routing-receipt").json()
            assert receipt_page["execution_id"] == str(run.id)
            (receipt,) = receipt_page["requests"]
            assert receipt["gateway_request_id"] == "b" * 32
            assert receipt["transport_attempts"] == dispatches
            assert not {"estimated_cost", "total_tokens", "usage"}.intersection(receipt)
            expected = payload.copy()
            if not allowed:
                expected.pop("estimated_cost", None)
                expected.pop("total_tokens", None)
                expected["result"] = public_result
            assert event == original
            assert stored["payload"] == {**expected, "message": None}
            assert live == {**original, "payload": expected}
            assert detail["result"] == expected["result"]
            standalone = client.get(f"{path}/result")
            if status is None:
                assert standalone.status_code == 409
            else:
                assert standalone.status_code == 200
                body = standalone.json()
                assert body["result"] == expected["result"]
                assert body["schema_validation"] == validation
                assert body["result_sha256"] == result_sha256(result)

        # A dispatch count is independent of whether the run had a price.
        (receipt,) = client.get(f"{path}/routing-receipt").json()["requests"]
        assert receipt["gateway_request_id"] == "b" * 32
        assert receipt["transport_attempts"] == dispatches
        assert "estimated_cost" not in receipt


def test_unmetered_application_report(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ordinary application document must still bind to its packed content."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    flow = _create_flow(db_session, test_viewer_user)
    result = {
        "continuation": {
            "thread_id": "invoice",
            "state": "open",
            "estimated_cost": 12,
        },
        "invoice_usd": 12,
        "cost": "label",
        "usage": {"unit": "hours", "rent_usd": 9},
        "budget": {"hours": 4, "invoice_usd": 12},
        "choices": [{"data": [{"refund_usd": 3}]}],
        "spend": {"cost_usd": 3, "limit_usd": 7, "source": "gateway"},
        "report_markdown": "Invoice total $12",
        "delta": {"previous_report": {"spend_usd": 2}},
        "shipped": [{"cost_usd": 4}],
        "projects": [{"cost_usd": 3, "lenses": [{"child": {"cost_usd": 3}}]}],
        "rollup": {"children_cost_usd": 3},
        "fan_out": {"max_cost_usd_per_child": 5},
        "inputs_declared": {"max_cost_usd_per_child": 5, "max_cost_usd": 15},
    }
    run = crud.crud_flow_execution.create(
        db_session, _run(flow_id=flow.id, result=result)
    )
    path = f"/flows/executions/{run.id}"
    with _reader(db_session, test_viewer_user) as client:
        for url in (path, f"{path}/result"):
            body = client.get(url).json()
            assert body["result"] == result
            results_bind_content(body["result"], result)


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [4.625, 0.0])
async def test_feedback_continuation_cost(
    db_session: Session,
    test_viewer_user: models.User,
    realtime_reads: None,
    monkeypatch: pytest.MonkeyPatch,
    amount: float,
) -> None:
    """A feedback snapshot alone can carry spend on a result-only update."""
    user = test_viewer_user
    flow = _create_flow(db_session, user)
    prior = crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id))
    continuation = {
        "thread_id": str(uuid4()),
        "state": "stopped",
        "stop_reason": "repair_runtime_failed",
        "repair_turns": 2,
        "max_turns": 5,
        "pending_feedback": 1,
        "head_sha": None,
        "expires_at": "2026-01-02T00:00:00",
    }
    limited = {
        "continuation": continuation,
        "resume_count": 1,
        "data": {"continuation": {**continuation, "estimated_cost": 23}},
    }
    result = {**limited, "continuation": {**continuation, "estimated_cost": amount}}
    digest = result_sha256(result)
    run = crud.crud_flow_execution.create(
        db_session,
        _run(
            flow_id=flow.id,
            status="FAILED",
            retry_of_execution_id=prior.id,
            result=deepcopy(result),
        ),
    )
    event: dict[str, Any] = {
        "type": "status_update",
        "account_id": str(user.account_id),
        "execution_id": str(run.id),
        "seq": 7,
        "payload": {"result": deepcopy(result)},
    }
    manager, sink, log_id = await _status_reader(db_session, user, event, monkeypatch)
    path = f"/flows/executions/{run.id}"
    with _reader(db_session, user) as client:
        for access in ("oss", "viewer", "denied", "oss"):
            allowed = _set_cost_access(monkeypatch, access)
            expected = result if allowed else limited
            detail = client.get(path).json()
            assert detail["retry_of_execution_id"] == str(prior.id)
            assert detail["result"] == expected
            standalone = client.get(f"{path}/result").json()
            assert standalone["result"] == expected
            assert standalone["result_sha256"] == digest
            (stored,) = client.get(f"{path}/logs").json()["logs"]
            assert stored["log_id"] == log_id
            assert stored["execution_id"] == str(run.id)
            assert stored["payload"]["result"] == expected
            sink.reset_mock()
            await manager.broadcast_json(event, event["account_id"])
            sink.send_text.assert_awaited_once()
            live = json.loads(sink.send_text.await_args.args[0])
            assert live == {**event, "payload": {"result": expected}}
    assert run.result == event["payload"]["result"] == result


@pytest.mark.asyncio
async def test_portfolio_result_cost(
    db_session: Session,
    test_viewer_user: models.User,
    realtime_reads: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the original capture and stop context across all Classic readers."""
    fixtures = Path(__file__).parents[1] / "fixtures/review/portfolio"
    schema = json.loads((fixtures / "schemas/portfolio-v1.json").read_text())
    report = json.loads((fixtures / "results/result-ceiling-stopped.json").read_text())
    report["inputs_declared"].update(max_cost_usd=5, invoice_usd=12)
    report.update(
        summary="Agency cost for this invoice is $12.",
        tool_calls=[{"arguments": {"cost_usd": 3, "max_cost_usd_per_child": 4}}],
        premium_requests=2,
        cost="label",
        usage={"hours": 3, "invoice_usd": 12},
        data=[{"refund_usd": 2, "usage": "indoor", "budget": {"hours": 5}}],
        token_metadata={"input_tokens": 2},
        lifetime_cost_usd=1.5,
    )
    validation = validate_result_document(report, schema)
    assert validation["valid"]
    digest = result_sha256(report)
    limited = deepcopy(report)
    del (
        limited["premium_requests"],
        limited["token_metadata"],
        limited["lifetime_cost_usd"],
    )
    for section in ("inputs_declared", "fan_out"):
        del limited[section]["max_cost_usd_per_child"]
    del limited["inputs_declared"]["max_cost_usd"]
    del limited["budget"]["max_cost_usd"], limited["budget"]["spent_usd"]
    del limited["rollup"]["children_cost_usd"]
    for project in limited["projects"]:
        del project["cost_usd"]
        for lens in project["lenses"]:
            if lens["child"] is not None:
                del lens["child"]["cost_usd"]

    user = test_viewer_user
    flow = _create_flow(db_session, user)
    run = crud.crud_flow_execution.create(
        db_session,
        _run(flow_id=flow.id, result=report, result_schema_validation=validation),
    )
    event: dict[str, Any] = {
        "type": "status_update",
        "account_id": str(user.account_id),
        "execution_id": str(run.id),
        "payload": {"result": deepcopy(report)},
    }
    manager, sink, _ = await _status_reader(db_session, user, event, monkeypatch)
    path = f"/flows/executions/{run.id}"
    with _reader(db_session, user) as client:
        for access in ("viewer", "denied", "oss"):
            allowed = _set_cost_access(monkeypatch, access)
            expected = report if allowed else limited
            detail = client.get(path).json()
            assert detail.get("cost_withheld", False) is not allowed
            assert detail["result"] == expected
            standalone = client.get(f"{path}/result").json()
            assert standalone["result"] == expected
            assert standalone["result_sha256"] == digest
            assert standalone["schema_validation"] == validation
            (stored,) = client.get(f"{path}/logs").json()["logs"]
            assert stored["payload"]["result"] == expected
            sink.reset_mock()
            await manager.broadcast_json(event, event["account_id"])
            sink.send_text.assert_awaited_once()
            assert json.loads(sink.send_text.await_args.args[0])["payload"] == {
                "result": expected
            }
    assert run.result == report == event["payload"]["result"]
    assert result_sha256(report) == digest


def _report_flow(db_session: Session, user: models.User) -> models.Flow:
    """Create a scheduled Delivery Report with a measured ceiling."""
    return crud.crud_flow.create(
        db=db_session,
        flow_in=schemas.FlowCreate(
            name="Report",
            prompt_template="Test",
            trigger_event_source="schedule",
            trigger_event_types=["schedule"],
            agent_type="codex",
            agent_config={"report_kind": "delivery_report", "limits": {"max_usd": 7}},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=user.account_id,
        ),
        account_id=user.account_id,
        created_by_user_id=user.id,
    )


def test_dedicated_report_without_finalizer_markers(
    db_session: Session,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dedicated reader also knows the report kind from its owning flow."""
    user = test_viewer_user
    flow = _report_flow(db_session, user)
    ordinary = {"invoice_usd": 12, "budget": {"hours": 4}}
    report = {
        **ordinary,
        "spend": {"cost_usd": 3, "total_tokens": 15, "limit_usd": 7},
        "shipped": [{"ref": "example/app#1", "cost_usd": 2, "runs": [{"cost_usd": 2}]}],
        "delta": {"previous_report": {"spend_usd": 1.5}},
    }
    run = crud.crud_flow_execution.create(
        db_session, _run(flow_id=flow.id, result=report)
    )
    with _reader(db_session, user) as client:
        for access in ("viewer", "oss"):
            allowed = _set_cost_access(monkeypatch, access)
            page = client.get(f"/delivery-reports/{run.id}").json()
            assert page["cost_usd"] == (3 if allowed else None)
            expected = (
                report
                if allowed
                else {
                    **ordinary,
                    "spend": {},
                    "shipped": [{"ref": "example/app#1"}],
                    "delta": {"previous_report": {}},
                }
            )
            assert page["report"] == {**expected, "proposal_actions": {}}
    assert run.result == report


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0.42, 0.0, None])
async def test_delivery_report_cost(
    db_session: Session,
    test_viewer_user: models.User,
    realtime_reads: None,
    monkeypatch: pytest.MonkeyPatch,
    amount: float | None,
) -> None:
    """Read the same finalized report with changing access and no outer charge."""
    user = test_viewer_user
    flow = _report_flow(db_session, user)
    previous = finalize_delivery_report({}, cost_usd=1.5)
    crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id, result=previous))
    run = crud.crud_flow_execution.create(db_session, _run(flow_id=flow.id))
    _gateway_row(db_session, user, run.id, amount, flow.id)
    bus = AsyncMock()
    worker = FlowExecutionOrchestrator(db_session, flow.id, {}, bus)
    worker.flow = flow
    monkeypatch.setattr(worker, "execution_log", run)
    report = worker._finalize_delivery_report(
        {
            "invoice_usd": 12,
            "cost": "label",
            "usage": {"hours": 3, "invoice_usd": 12},
            "budget": {"hours": 4},
            "data": [{"refund_usd": 3, "usage": "indoor"}],
            "premium_requests": 2,
            "lifetime_cost_usd": 1.5,
            "token_metadata": {"input_tokens": 2},
            "tool_calls": [{"arguments": {"cost_usd": 23, "input_tokens": 4}}],
            "shipped": [{"ref": "example/app#1", "cost_usd": 0.25}],
            "spend": {"skipped_for_budget": ["example/app#2"]},
            "response": {"usage": {"total_tokens": 15, "cost": amount}},
        }
    )
    assert report["spend"]["cost_usd"] == amount
    assert report["spend"]["limit_usd"] == 7
    assert report["delta"]["previous_report"]["spend_usd"] == 1.5
    assert "$7.00" in report["report_markdown"]
    await worker._update_execution_log(result=report)
    event = json.loads(bus.publish.await_args.args[1])
    assert "estimated_cost" not in event["payload"]
    manager, sink, _ = await _status_reader(db_session, user, event, monkeypatch)

    limited = deepcopy(report)
    del limited["spend"]["cost_usd"], limited["spend"]["limit_usd"]
    del limited["report_markdown"], limited["delta"]["previous_report"]["spend_usd"]
    del limited["shipped"][0]["cost_usd"], limited["response"]["usage"]
    del (
        limited["premium_requests"],
        limited["token_metadata"],
        limited["lifetime_cost_usd"],
    )
    assert report["spend"]["total_tokens"] == 15
    del limited["spend"]["total_tokens"]
    path = f"/flows/executions/{run.id}"
    with _reader(db_session, user) as client:
        for access in ("viewer", "denied", "oss"):
            allowed = _set_cost_access(monkeypatch, access)
            expected = report if allowed else limited
            price = amount if allowed else None
            page = client.get(f"/delivery-reports/{run.id}").json()
            rows = client.get("/delivery-reports").json()["items"]
            row = next(item for item in rows if item["id"] == str(run.id))
            assert row["cost_usd"] == page["cost_usd"] == price
            assert all(item["cost_withheld"] is not allowed for item in rows)
            assert page["cost_withheld"] is not allowed
            assert page["report"] == {**expected, "proposal_actions": {}}
            assert client.get(path).json()["result"] == expected
            standalone = client.get(f"{path}/result").json()
            assert standalone["result"] == expected
            assert standalone["result_sha256"] == result_sha256(report)
            (stored,) = client.get(f"{path}/logs").json()["logs"]
            assert stored["payload"]["result"] == expected
            sink.reset_mock()
            await manager.broadcast_json(event, event["account_id"])
            sink.send_text.assert_awaited_once()
            assert (
                json.loads(sink.send_text.await_args.args[0])["payload"]["result"]
                == expected
            )
    assert run.result == report == event["payload"]["result"]


@pytest.mark.parametrize(
    ("access", "amount", "visible_price"),
    [("owner", 0, 0), ("owner", False, None), ("viewer", 0, None), ("veto", 0, None)],
)
def test_legacy_delivery_report_cost(
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
    amount: int | bool,
    visible_price: int | None,
) -> None:
    """A dedicated report can predate the finalizer's schema and source markers."""
    user = test_viewer_user if access == "viewer" else test_user
    monkeypatch.setattr(permissions, "_plugin_require_permission", object())
    assert has_permission(user, "view_flows", db_session)
    assert has_permission(user, "view_cost", db_session) == (access != "viewer")
    if access == "veto":
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
    flow = _report_flow(db_session, user)
    report = {
        "spend": {"cost_usd": amount, "limit_usd": 7, "total_tokens": 15},
        "shipped": [{"ref": "example/app#1", "cost_usd": 0.25}],
        "delta": {"previous_report": {"spend_usd": 1.5, "shipped": 2}},
        "report_markdown": "This run had a $7.00 ceiling.",
        "proposal_actions": {},
    }
    run = crud.crud_flow_execution.create(
        db_session, _run(flow_id=flow.id, result=deepcopy(report))
    )
    preferences = console_preference.get(db_session, user)
    console_preference.update(
        db_session, user, revision=preferences.revision, changes={"new_console": True}
    )
    withheld = access != "owner"
    with _reader(db_session, user) as client:
        path = f"/delivery-reports/{run.id}"
        page = client.get(path).json()
        (row,) = client.get("/delivery-reports").json()["items"]
        (week,) = client.post("/delivery-reports/page", json={}).json()["items"]
        summary = client.get(path + "/summary").json()
        work = client.post(path + "/work/page", json={}).json()
        for result in (week, summary):
            assert result["cost_withheld"] is withheld
            assert ("cost_usd" in result) is not withheld
            assert result.get("cost_usd") == visible_price
        assert work["cost_withheld"] is withheld
        assert ("cost_usd" in work["items"][0]) is not withheld
        assert ("cost_per_pr" in week) is not withheld
    assert page["report"] == (
        {
            "spend": {},
            "shipped": [{"ref": "example/app#1"}],
            "delta": {"previous_report": {"shipped": 2}},
            "proposal_actions": {},
        }
        if withheld
        else report
    )
    assert row["cost_usd"] == page["cost_usd"] == visible_price
    assert row["cost_withheld"] is page["cost_withheld"] is withheld
    assert run.result == report


def test_flows_runs_and_spend_state_one_cost(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    runs: tuple[models.FlowExecution, ...],
) -> None:
    """Priced, unpriced and re-priced runs add up the same on all three pages."""
    root, child = runs
    flow_id = str(root.flow_id)
    unpriced = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=root.flow_id,
            start_time=root.start_time,
            status="SUCCEEDED",
            # Written before anybody knew the price, and never corrected.
            estimated_cost=0,
        ),
    )
    _gateway_row(db_session, test_user, unpriced.id, None, flow_id=root.flow_id)
    # A price set after the run is written to its receipts, not to the run.
    db_session.query(models.ApiUsage).filter_by(flow_execution_id=child.id).update(
        {"estimated_cost": 2.0}
    )
    db_session.commit()

    since = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    flow = next(
        item
        for item in client.get(
            "/api/v1/flows/summary",
            params={"include_stats": True, "stats_since": since},
        ).json()
        if item["id"] == flow_id
    )
    group = client.get("/api/v1/runs/groups?by=flow").json()["items"][0]
    spend = client.get("/api/v1/cost/spend/groups?dimension=flow&range=30d").json()
    row = next(item for item in spend["groups"] if item["key"] == flow_id)

    assert group["runs"] == 3 and group["priced_runs"] == 2
    assert group["estimated_cost_usd"] == 2.25
    assert flow["execution_stats"]["cost"] == 2.25
    assert row["amount"] == 2.25 and row["unpriced"] == 1
