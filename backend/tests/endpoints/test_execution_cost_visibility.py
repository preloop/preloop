"""Cost visibility on the execution readers used by the console."""

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints import delivery_reports, flows
from preloop.cra.evidence_pack import results_bind_content
from preloop.models import crud, models, schemas
from preloop.plugins import account_hooks
from preloop.services import websocket_manager
from preloop.services.delivery_report import finalize_delivery_report
from preloop.services.execution_event_cost import ExecutionRecipient
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.flow_result_schema import validate_result_document
from preloop.services.review_completion_evidence import result_sha256
from preloop.utils import permissions

from tests.endpoints.test_delivery_reports import _flow as _report_flow
from tests.endpoints.test_flow_execution_totals import _create_flow, _gateway_row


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
        for suffix in ("", "/metrics", "/tree", "/gateway-events", "/logs"):
            assert client.get(f"{prefix}/{foreign.id}{suffix}").status_code == 404
        page = client.get(prefix)
        assert page.headers["X-Total-Count"] == "2"
        rows = {item["id"]: item for item in page.json()}
        assert set(rows) == {str(root.id), str(child.id)}
        assert rows[str(child.id)]["resume_of"] == str(root.id)
        detail = client.get(path).json()
        for row in (detail, rows[str(root.id)]):
            assert row["token_usage"]["total_tokens"] == row["total_tokens"] == 15
            assert row["tool_calls_count"] == 2
            assert row["resume_totals"]["total_tokens"] == 30
            assert row.get("cost_withheld", False) == (not visible)
            assert row["estimated_cost"] == (0.42 if visible else None)
            assert row["resume_totals"]["estimated_cost"] == (0.85 if visible else None)
            if not visible:
                assert row["cost_priced_at"] is None
        details = detail["trigger_event_details"]
        assert details["_stop_coverage"]["children"][0]["status"] == "STOPPED"
        metadata = details["payload"]["children"]["task"]["metadata"]
        assert metadata["preloop.ai/tokens"] == 5
        assert ("preloop.ai/cost" in metadata) == visible
        assert ("0.43" in detail["resolved_input_prompt"]) == visible
        assert ("tree_cost_usd" in details["_stop_coverage"]) == visible
        metrics = client.get(f"{path}/metrics").json()
        assert metrics["token_usage"]["total_tokens"] == 15
        assert metrics["api_requests"] == 1
        assert metrics["estimated_cost"] == (0.42 if visible else None)
        if not visible:
            assert metrics["cost_withheld"] is True
            assert not any(
                "usd" in str(metrics[key])
                for key in ("limits", "limit_sources", "limit_status")
            )
            assert "has_pricing" not in metrics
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
                assert all(row["estimated_cost"] is None for row in group["executions"])
        for surface in (
            "logs",
            "gateway-events",
            "gateway-events?metadata_only=true",
            f"gateway-events/{event.id}",
        ):
            body = client.get(f"{path}/{surface}").json()
            payload = (body["logs"][0] if "logs" in body else body)["payload"]
            assert payload["total_tokens"] == 15
            assert ("estimated_cost" in payload) == visible
            assert ("budget" in payload) == visible
            if "response" in payload:
                usage = payload["response"]["usage"]
                assert usage["total_tokens"] == 15
                assert ("cost" in usage) == visible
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
        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda context, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
        restricted = client.get(f"{path}/metrics").json()
        assert restricted["limits"] == {"max_turns": 10}
        assert restricted["limit_sources"] == {"max_turns": "flow"}
        assert restricted["limit_status"] == {"turns": 1, "total_tokens": 15}
        assert restricted["cost_withheld"] is True
        assert restricted["estimated_cost"] is None

        def fail(*args: object, **kwargs: object) -> None:
            raise ValueError("unavailable")

        monkeypatch.setattr(ExecutionMetricsService, "get_execution_metrics", fail)
        fallback = client.get(f"{path}/metrics").json()
        assert fallback["estimated_cost"] is None
        assert fallback["cost_withheld"] is True
        assert "has_pricing" not in fallback
        assert "estimated_cost_usd" not in fallback["limit_status"]


def test_stored_execution_messages_keep_nonmonetary_fields() -> None:
    """Project metering envelopes and the controller's stop summary only."""
    from preloop.services.execution_visibility import without_event_cost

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
    assert without_event_cost(event) == {
        "type": "token_usage_update",
        "seq": 5,
        "payload": {"total_tokens": 35, "token_usage": {"output_tokens": 5}},
    }
    event = {
        "type": "milestone",
        "payload": {
            "milestone": "tree_stopped",
            "message": "One stopped; tree cost $1.00",
            "_stop_coverage": {"children": [{"cost_usd": 1, "outcome": "stopped"}]},
        },
    }
    projected = without_event_cost(event)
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
    }
    usage = {"input_tokens": 10, "output_tokens": 5}
    result = {
        **ordinary,
        "usage": {**usage, "cost": str(amount)},
        "choices": [{"delta": {"usage": {**usage, "total_cost_usd": 0}}}],
        "response": {
            "usage": {**usage, "cost_details": {"fee": amount}},
            "stream_events": [{"data": {"usage": {"cost_usd": amount, **usage}}}],
        },
    }
    public_result = {
        **ordinary,
        "usage": usage,
        "choices": [{"delta": {"usage": usage}}],
        "response": {"usage": usage, "stream_events": [{"data": {"usage": usage}}]},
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
    # Park finalization sends the measurements without a status transition.
    await worker._update_execution_log(
        status=status,
        result=result,
        tool_calls_count=2,
        total_tokens=15,
        estimated_cost=amount,
        end_time=datetime.now(UTC),
    )
    bus.publish.assert_awaited_once()
    event = json.loads(bus.publish.await_args.args[1])
    payload = event["payload"]
    assert event["type"] == "status_update" and event["seq"] > 0
    assert event["lifecycle_seq"] > 0
    assert payload.get("status") == status
    assert payload["fleet_context"]["parent_execution_id"] == str(parent.id)
    assert payload["estimated_cost"] == amount and payload["result"] == result
    assert payload["total_tokens"] == 15 and payload["tool_calls_count"] == 2

    manager, sink, log_id = await _status_reader(
        db_session, test_viewer_user, event, monkeypatch
    )
    path = f"/flows/executions/{run.id}"
    with _reader(db_session, test_viewer_user) as client:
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
            assert detail["total_tokens"] == 15 and detail["tool_calls_count"] == 2
            expected = payload.copy()
            if not allowed:
                del expected["estimated_cost"]
                expected["result"] = public_result
            assert stored["payload"] == {**expected, "message": None}
            assert live == {**event, "payload": expected}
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
        "cost": "123",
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
        "payload": {"result": deepcopy(result)},
    }
    manager, sink, _ = await _status_reader(db_session, user, event, monkeypatch)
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
            assert stored["payload"]["result"] == expected
            sink.reset_mock()
            await manager.broadcast_json(event, event["account_id"])
            sink.send_text.assert_awaited_once()
            live = json.loads(sink.send_text.await_args.args[0])
            assert live["payload"]["result"] == expected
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
    )
    validation = validate_result_document(report, schema)
    assert validation["valid"]
    digest = result_sha256(report)
    limited = deepcopy(report)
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
    flow = crud.crud_flow.create(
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
    )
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
    del limited["shipped"][0]["cost_usd"], limited["response"]["usage"]["cost"]
    assert limited["spend"]["total_tokens"] == 15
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
    flow = _report_flow(db_session, user.account_id, report=True)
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
    with _reader(db_session, user) as client:
        page = client.get(f"/delivery-reports/{run.id}").json()
        (row,) = client.get("/delivery-reports").json()["items"]
    withheld = access != "owner"
    assert page["report"] == (
        {
            "spend": {"total_tokens": 15},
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
