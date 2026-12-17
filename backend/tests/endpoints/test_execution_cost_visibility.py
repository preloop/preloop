"""Cost visibility on the execution readers used by the console."""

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

from tests.endpoints.test_flow_execution_totals import _create_flow, _gateway_row


def _run(**fields: object) -> schemas.FlowExecutionCreate:
    """Supply only persisted fields relevant to the projection being checked."""
    return schemas.FlowExecutionCreate.model_validate({"status": "SUCCEEDED", **fields})


def _reader(db: Session, user: models.User) -> TestClient:
    """Exercise the real response validators without starting app services."""
    app = FastAPI()
    app.include_router(flows.router)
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
    # Use the real role resolver and seeded grants with the OSS route wrappers.
    if access != "oss":
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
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
