"""Gateway price coverage on the Flow catalogue and detail reads."""

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.endpoints import flows
from preloop.models import crud, models
from preloop.models.crud.base import CRUDBase
from preloop.utils import permissions


@pytest.fixture
def reader(db_session: Session) -> models.User:
    """Create a passwordless member for the synthetic catalogue."""
    account = crud.crud_account.create(db_session, obj_in={}, commit=False)
    name = f"reader-{uuid4().hex}"
    return CRUDBase(models.User).create(
        db_session,
        obj_in=dict(account_id=account.id, username=name, email=f"{name}@example.com"),
        commit=False,
    )


def _flow(db: Session, reader: models.User, name: str) -> models.Flow:
    """Store a definition without triggering any work."""
    return CRUDBase(models.Flow).create(
        db,
        obj_in=dict(
            name=name,
            account_id=reader.account_id,
            created_by_user_id=reader.id,
            prompt_template="Example",
            agent_config={},
        ),
        commit=False,
    )


def _run(
    db: Session,
    flow: models.Flow,
    *prices: float | None,
    days: int = 0,
    empty: bool = False,
    **fields: Any,
) -> None:
    """Store a run and its gateway receipts, independently of the stored rollup."""
    run = CRUDBase(models.FlowExecution).create(
        db,
        obj_in=dict(
            flow_id=flow.id,
            status="SUCCEEDED",
            start_time=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(days=days),
            estimated_cost=99,
        ),
        commit=False,
    )
    for price in prices:
        CRUDBase(models.ApiUsage).create(
            db,
            obj_in=dict(
                account_id=flow.account_id,
                flow_id=flow.id,
                flow_execution_id=run.id,
                action_type="model_gateway",
                endpoint="/example",
                method="POST",
                status_code=200,
                duration=0.1,
                prompt_tokens=0 if empty else 8,
                completion_tokens=0 if empty else 3,
                total_tokens=0 if empty else 11,
                cache_read_tokens=0 if empty else 2,
                cache_creation_tokens=0 if empty else 1,
                estimated_cost=price,
                **fields,
            ),
            commit=False,
        )


def test_flow_price_batch(db_session: Session, reader: models.User) -> None:
    """Window and lifetime preserve nulls, measured zero and mixed receipts."""
    db = db_session
    cases: dict[str, tuple[tuple[float | None, ...], float | None, int | None]] = {
        "absent": ((), None, None),
        "unknown": ((None,), None, 1),
        "zero": ((0,), 0, 0),
        "known": ((1.75,), 1.75, 0),
        "partial": ((1.75, None), 1.75, 1),
        "partial zero": ((None, 0), 0, 1),
    }
    ids = {}
    for name, (prices, _, _) in cases.items():
        flow = _flow(db, reader, name)
        _run(db, flow, *prices)
        ids[name] = flow.id
    since = datetime.now(timezone.utc) - timedelta(days=1)
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        by_id: dict[datetime | None, dict[Any, Any]] = {}
        for window in (None, since):
            statements.clear()
            rows = crud.crud_flow_execution.get_execution_stats_for_flows(
                db, list(ids.values()), start_date=window
            )
            assert len(statements) == (2 if window is None else 5)
            by_id[window] = {row.flow_id: row for row in rows}
    finally:
        event.remove(engine, "before_cursor_execute", record)

    for name, (prices, amount, missing) in cases.items():
        lifetime = by_id[None][ids[name]]
        period = by_id[since][ids[name]]
        assert lifetime.estimated_cost == period.estimated_cost == amount, name
        assert period.cost == amount, name
        assert lifetime.unpriced_requests == period.window_unpriced_requests == missing
        assert lifetime.token_usage == period.token_usage
        if prices:
            assert period.token_usage["total_tokens"] == len(prices) * 11
            assert period.token_usage["cache_read_tokens"] == len(prices) * 2
            assert period.token_usage["cache_write_tokens"] == len(prices)
        else:
            assert period.token_usage is None


def test_flow_legacy_prices(db_session: Session, reader: models.User) -> None:
    """Respect explicit missing prices and later resolution of a preflight miss."""
    flow = _flow(db_session, reader, "Legacy")
    unavailable = {"budget": {"pricing_available": False}}
    _run(db_session, flow, 0, cost_source="unpriced")
    _run(db_session, flow, 0, meta_data=unavailable)
    _run(db_session, flow, 0, cost_source="subscription", meta_data=unavailable)
    _run(db_session, flow, 2, meta_data=unavailable)
    _run(db_session, flow, 7, cost_source="unpriced")
    _run(db_session, flow, 8, currency="EUR")
    _run(db_session, flow, 9, None, meta_data={"purpose": "replay_validation"})
    (row,) = crud.crud_flow_execution.get_execution_stats_for_flows(
        db_session, [flow.id], start_date=datetime.now(timezone.utc) - timedelta(days=1)
    )
    assert row.estimated_cost == row.cost == 2
    assert row.unpriced_requests == row.window_unpriced_requests == 4
    assert row.token_usage["total_tokens"] == 66


def test_flow_price_readers(
    db_session: Session, reader: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full, summary and detail agree on independently scoped price coverage."""
    flow = _flow(db_session, reader, "Mixed")
    _run(db_session, flow, 1.75, days=2)
    _run(db_session, flow, None)
    idle = _flow(db_session, reader, "Idle")
    app = FastAPI()
    app.include_router(flows.router)
    app.dependency_overrides[flows.get_db] = lambda: db_session
    app.dependency_overrides[flows.get_current_active_user] = lambda: reader
    app.dependency_overrides[flows.get_current_actor] = lambda: reader
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    # This roleless OSS member sees price coverage. Under RBAC even the
    # unpriced count and token usage would be withheld without view_cost.
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    with TestClient(app) as client:
        for path in ("/flows", "/flows/summary"):
            pages = [
                client.get(
                    path,
                    params=dict(include_stats=True, stats_since=since, skip=i, limit=1),
                )
                for i in range(2)
            ]
            assert all(p.headers["X-Total-Count"] == "2" for p in pages)
            stats = {r["id"]: r["execution_stats"] for p in pages for r in p.json()}
            assert stats[str(idle.id)]["cost"] is None
            row = stats[str(flow.id)]
            assert row["runs"] == 1 and row["total_execs"] == 2
            assert row["cost"] is None and row["window_unpriced_requests"] == 1
            assert row["token_usage"]["total_tokens"] == 11
            if path == "/flows/summary":
                assert row["estimated_cost"] is row["unpriced_requests"] is None
            else:
                assert row["estimated_cost"] == 1.75 and row["unpriced_requests"] == 1
        empty = client.get(f"/flows/{idle.id}").json()["execution_stats"]
        assert empty["estimated_cost"] is empty["unpriced_requests"] is None
        detail = client.get(f"/flows/{flow.id}").json()["execution_stats"]
        summary = client.get("/flows/summary?include_stats=true").json()
        lifetime = next(
            r["execution_stats"] for r in summary if r["id"] == str(flow.id)
        )
        for row in (detail, lifetime):
            assert row["estimated_cost"] == 1.75
            assert row["unpriced_requests"] == 1
            assert row["token_usage"]["total_tokens"] == 22
            assert "cost" not in row and "window_unpriced_requests" not in row

        # A newly priced run in this window makes both figures subtotals.
        _run(db_session, flow, 0)
        full = client.get("/flows", params={"stats_since": since}).json()
        mixed = next(r["execution_stats"] for r in full if r["id"] == str(flow.id))
        assert mixed["estimated_cost"] == 1.75 and mixed["cost"] == 0
        assert mixed["window_unpriced_requests"] == mixed["unpriced_requests"] == 1

        # Check Enterprise withholding after scope for the same roleless creator.
        # This fixture does not establish access to Enterprise routes.
        monkeypatch.setattr(permissions, "_plugin_require_permission", object())
        for path in ("/flows", "/flows/summary"):
            rows = client.get(
                path, params=dict(include_stats=True, stats_since=since)
            ).json()
            row = next(r["execution_stats"] for r in rows if r["id"] == str(flow.id))
            assert row["runs"] == 2 and row["total_execs"] == 3
            assert row["cost"] is row["window_unpriced_requests"] is None
            assert row["estimated_cost"] is row["unpriced_requests"] is None
            assert row["token_usage"] is None

        detail = client.get(f"/flows/{flow.id}").json()["execution_stats"]
        summary = client.get("/flows/summary?include_stats=true").json()
        lifetime = next(
            r["execution_stats"] for r in summary if r["id"] == str(flow.id)
        )
        assert detail["runs"] == 3
        assert "runs" not in lifetime
        for row in (detail, lifetime):
            assert row["total_execs"] == 3
            assert row["estimated_cost"] is row["unpriced_requests"] is None
            assert row["token_usage"] is None
            assert "cost" not in row and "window_unpriced_requests" not in row


def test_flow_non_billable_receipts(db_session: Session, reader: models.User) -> None:
    """An empty response or subscription without a price cannot make a partial."""
    flow = _flow(db_session, reader, "Covered")
    _run(db_session, flow, 1.75)
    _run(db_session, flow, None, empty=True)
    _run(db_session, flow, None, cost_source="subscription")
    (row,) = crud.crud_flow_execution.get_execution_stats_for_flows(
        db_session, [flow.id], start_date=datetime.now(timezone.utc) - timedelta(days=1)
    )
    assert row.estimated_cost == row.cost == 1.75
    assert row.unpriced_requests == row.window_unpriced_requests == 0
    assert row.token_usage["total_tokens"] == 22


def test_flow_price_order(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rank the visible window before slicing, including ties and missing prices."""
    from preloop.plugins import account_hooks

    from .test_flow_run_visibility import _client, _members

    db = db_session
    reader, peer = _members(db, "executor")
    private = _flow(db, peer, "A private")
    _run(db, private, 100)
    idle = _flow(db, reader, "B idle")
    absent = _flow(db, reader, "C absent")
    _run(db, absent)
    unknown = _flow(db, reader, "D unpriced")
    _run(db, unknown, 90, cost_source="unpriced")
    _run(db, unknown, 70, days=3)
    zero = _flow(db, reader, "Z zero")
    _run(db, zero, 0)
    partial = _flow(db, reader, "Y partial")
    _run(db, partial, 0, None)
    low = _flow(db, reader, "Low")
    _run(db, low, 1)
    _run(db, low, 55, currency="EUR")
    twins = [_flow(db, reader, "Same") for _ in range(2)]
    for flow in twins:
        _run(db, flow, 2, None)
    top = sorted(twins, key=lambda flow: flow.id)
    missing = [idle, absent, unknown, private]
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    with _client(db, reader, monkeypatch) as client:
        for key, measured in (
            ("cost", [partial, zero, low, *top]),
            ("-cost", [*top, low, partial, zero]),
        ):
            rows = []
            for skip in range(0, 9, 3):
                page = client.get(
                    "/flows/summary",
                    params=dict(
                        stats_since=since,
                        sort=[key, "flow"],
                        include_stats=True,
                        skip=skip,
                        limit=3,
                    ),
                )
                assert page.status_code == 200 and page.headers["X-Total-Count"] == "9"
                rows.extend(page.json())
            assert [r["id"] for r in rows] == [str(f.id) for f in measured + missing]
            assert rows[-1]["execution_stats"] is None
            assert all(r["execution_stats"]["cost"] is None for r in rows[-4:-1])
            assert rows[-2]["execution_stats"]["window_unpriced_requests"] == 1

        monkeypatch.setattr(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: account_hooks.Decision(
                "deny" if action == "view_cost" else "allow"
            ),
        )
        for sort in (["flow", "-cost"], ["tokens"]):
            result = client.get("/flows/summary", params={"sort": sort, "limit": 0})
            assert result.status_code == 403
