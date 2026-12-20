"""The Overview transport preserves independent route authorization."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request, Response

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.endpoints.overview import (
    overview_reads,
    price_overrides_readable,
    router,
)

PARAMS = {
    "start_date": "2026-10-01T00:00:00.000Z",
    "prior_start": "2026-09-01T00:00:00.000Z",
    "prior_end": "2026-10-01T00:00:00.000Z",
    "now": "2026-10-28T01:00:00.000Z",
}


@pytest.mark.asyncio
async def test_overview_keeps_tenant_role_and_partial_failures() -> None:
    app = FastAPI()
    active = 0
    peak = 0
    seen: list[str] = []
    restricted = {"users", "policies/notices/summary", "flows/executions"}

    async def identity(request: Request) -> str:
        token = request.headers.get("authorization", "")
        if not token.startswith("Bearer tenant-"):
            raise HTTPException(401)
        return token.removeprefix("Bearer ")

    app.dependency_overrides[get_current_active_user] = identity
    app.dependency_overrides[price_overrides_readable] = lambda: True
    app.include_router(router, prefix="/api/v1")

    @app.get("/api/v1/{path:path}")
    async def authorized_read(
        path: str, tenant: str = Depends(identity)
    ) -> dict[str, str]:
        nonlocal active, peak
        seen.append(path)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.001)
            if path in restricted and tenant != "tenant-admin":
                raise HTTPException(403)
            if path == "trackers":
                raise HTTPException(503)
            return {"tenant": tenant, "path": path}
        finally:
            active -= 1

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        assert (
            await client.get("/api/v1/overview/bootstrap", params=PARAMS)
        ).status_code == 401
        tenants = ("tenant-reader", "tenant-admin", "tenant-other")
        responses = await asyncio.gather(
            *(
                client.get(
                    "/api/v1/overview/bootstrap",
                    params=PARAMS,
                    headers={"Authorization": f"Bearer {tenant}"},
                )
                for tenant in tenants
            )
        )
        for tenant, response in zip(tenants, responses, strict=False):
            assert response.status_code == 200
            lines = [json.loads(line) for line in response.text.splitlines()]
            results = lines[1:]
            assert len(results) == len(lines[0]["paths"]) == 32
            for result in results:
                path = result["url"].split("?")[0].removeprefix("/api/v1/")
                if path in restricted and tenant != "tenant-admin":
                    assert result["status"] == 403
                elif path == "trackers":
                    assert result["status"] == 503
                else:
                    assert result["status"] == 200
                    assert json.loads(result["body"])["tenant"] == tenant
            assert response.headers["cache-control"] == "no-store"
    assert 1 < peak <= 4
    assert active == 0
    assert all("bootstrap" not in path for path in seen)
    assert "mcp-findings" not in seen


def test_overview_reads_only_the_requested_attention_and_inventory_pages() -> None:
    """Keep distinct session, approval, search and audit scopes in the full read."""
    paths = overview_reads(
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, 1, tzinfo=timezone.utc),
    )

    def queries(path: str) -> list[str]:
        prefix = f"/api/v1/{path}?"
        return [url.removeprefix(prefix) for url in paths if url.startswith(prefix)]

    start = "start_date=2026-10-01T00%3A00%3A00.000Z"
    assert queries("approval-requests") == ["limit=100&status=pending", "limit=100"]
    assert queries("runtime-sessions") == [
        f"sort=started&{start}&status=all&limit=1",
        "start_date=2026-10-21T01%3A00%3A00.000Z&status=all&limit=100",
    ]
    assert queries("audit-logs/overview") == [f"{start}&exceptions_limit=12"]
    assert queries("account/gateway-usage/search") == [
        f"{start}&limit=100&include_total=false",
        "limit=12&include_total=false",
    ]
    assert queries("flows/executions") == [
        "part=page&limit=100",
        "part=page&limit=25&status=FAILED",
    ]
    assert queries("policies/notices/summary") == ["days=7&include_blocks=true"]


@pytest.mark.parametrize("view_cost", [True, False])
def test_execution_page_keeps_row_scope_and_usage_mask(
    monkeypatch: pytest.MonkeyPatch, view_cost: bool
) -> None:
    """Only the independent total may differ from the paginated response."""
    from preloop.api.endpoints import flows
    from preloop.models import models, schemas

    user = Mock(spec=models.User, account_id=uuid4(), id=uuid4())
    db = Mock()
    now = datetime(2026, 10, 28, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=uuid4(),
        flow_id=uuid4(),
        flow=SimpleNamespace(name="Example flow"),
        status="FAILED",
        start_time=now,
        created_at=now,
        updated_at=now,
        estimated_cost=2.5,
        total_tokens=12,
    )
    page = Mock(return_value=[row])
    count = Mock(return_value=37)
    monkeypatch.setattr(flows.crud_flow_execution, "get_multi", page)
    monkeypatch.setattr(flows.crud_flow_execution, "count", count)
    monkeypatch.setattr(flows, "own_work_user_id", Mock(return_value=user.id))
    can_read = Mock(return_value=view_cost)
    monkeypatch.setattr(flows.work_selection, "holds_permission", can_read)
    for name in (
        "_project_models_used",
        "_project_execution_runners",
        "project_execution_totals",
        "project_resume_lineage",
    ):
        monkeypatch.setattr(flows, name, Mock())

    args = dict(db=db, current_user=user, limit=25, status=["FAILED"])
    response = Response()
    rows = flows.read_flow_executions(**args, response=response, part="page")
    count.assert_not_called()
    assert "X-Total-Count" not in response.headers
    can_read.assert_called_once_with(db, user, "view_cost")
    assert page.call_args.kwargs["account_id"] == user.account_id
    assert page.call_args.kwargs["owner_user_id"] == user.id
    assert page.call_args.kwargs["statuses"] == ["FAILED"]
    projected = schemas.FlowExecutionListResponse.model_validate(rows[0])
    assert projected.total_tokens == (12 if view_cost else None)
    assert projected.estimated_cost == (2.5 if view_cost else None)

    combined = flows.read_flow_executions(**args, response=response)
    assert response.headers["X-Total-Count"] == "37"
    assert projected == schemas.FlowExecutionListResponse.model_validate(combined[0])
    assert page.call_args_list[0] == page.call_args_list[1]
    total = Response()
    assert flows.read_flow_executions(**args, response=total, part="count") == []
    assert total.headers["X-Total-Count"] == "37"
    assert page.call_count == count.call_count == 2


def test_overview_manifest_has_fixed_rolling_attention_windows() -> None:
    paths = overview_reads(
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, 1, tzinfo=timezone.utc),
    )
    from urllib.parse import parse_qs, urlparse

    queries = [parse_qs(urlparse(path).query) for path in paths]
    assert any(
        query.get("start_date") == ["2026-09-28T01:00:00.000Z"]
        and query.get("breakdown") == ["models"]
        for query in queries
    )
    assert any(
        query.get("start_date") == ["2026-10-21T01:00:00.000Z"]
        and query.get("limit") == ["100"]
        for query in queries
    )
    assert all("sessions" not in query.get("breakdown", []) for query in queries)
    assert len(set(paths)) == len(paths)
    assert sum(query.get("breakdown") == ["agents"] for query in queries) == 1
    assert (
        sum(
            query.get("breakdown") == ["models", "flows", "tool_invocations", "days"]
            for query in queries
        )
        == 1
    )


def test_overview_manifest_starts_headline_and_inventory_identities() -> None:
    paths = overview_reads(
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, 1, tzinfo=timezone.utc),
    )
    assert paths[0].startswith("/api/v1/account/gateway-usage/summary?")
    assert "include_breakdown=false" in paths[0]
    assert paths[1:4] == [
        "/api/v1/agents?status=all&limit=100",
        "/api/v1/flows/summary",
        "/api/v1/ai-models",
    ]


def test_overview_manifest_requests_compact_model_usage() -> None:
    paths = overview_reads(
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, 1, tzinfo=timezone.utc),
    )
    from urllib.parse import parse_qs, urlparse

    model_paths = [
        urlparse(path)
        for path in paths
        if urlparse(path).path.startswith("/api/v1/ai-models/overview")
    ]
    assert len(model_paths) == 1
    assert model_paths[0].path == "/api/v1/ai-models/overview/usage"
    assert parse_qs(model_paths[0].query) == {"start_date": [PARAMS["start_date"]]}


@pytest.mark.asyncio
async def test_disconnect_cancels_queued_and_running_reads() -> None:
    from preloop.api.endpoints.overview import stream_reads

    app = FastAPI()
    started = asyncio.Event()
    active = 0

    @app.get("/slow/{item}")
    async def slow(item: str) -> None:
        nonlocal active
        active += 1
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1

    request = Request(
        {"type": "http", "app": app, "headers": [], "client": ("127.0.0.1", 1234)}
    )
    response = stream_reads(request, [f"/slow/{i}" for i in range(12)])
    iterator = response.body_iterator
    await anext(iterator)
    await asyncio.wait_for(started.wait(), timeout=1)
    await iterator.aclose()
    assert active == 0
    assert app.state.overview_read_slots._value == 4
    assert app.state.overview_pending_reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [60, 64])
async def test_pending_limit_returns_unavailable_without_dispatch(pending: int) -> None:
    from preloop.api.endpoints.overview import stream_reads

    app = FastAPI()
    app.state.overview_pending_reads = pending
    request = Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("localhost", 80),
            "scheme": "http",
            "path": "/",
        }
    )
    response = stream_reads(request, ["/would-not-run"])
    lines = [json.loads(line) async for line in response.body_iterator]
    assert lines[1]["status"] == 503
    assert app.state.overview_pending_reads == pending


def test_plan_without_custom_prices_does_not_read_them() -> None:
    """A Free account got a 402 for this read on every Overview refresh."""
    args = (
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, 1, tzinfo=timezone.utc),
    )
    with_prices = overview_reads(*args)
    without = overview_reads(*args, price_overrides=False)
    assert any("pricing-overrides" in path for path in with_prices)
    assert not any("pricing-overrides" in path for path in without)
    assert len(without) == len(with_prices) - 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("superuser", "listed"), [(False, False), (True, True)])
async def test_shell_reads_update_status_only_for_instance_admins(
    superuser: bool, listed: bool
) -> None:
    """Other users got a 403 for the update status on every refresh."""
    app = FastAPI()
    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(
        is_superuser=superuser
    )
    app.include_router(router, prefix="/api/v1")

    @app.get("/api/v1/{path:path}")
    async def read(path: str) -> dict[str, str]:
        return {"path": path}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.get("/api/v1/overview/shell")
    manifest = json.loads(response.text.splitlines()[0])["paths"]
    assert manifest[:2] == ["/api/v1/features", "/api/v1/auth/users/me"]
    assert ("/api/v1/version/status" in manifest) is listed
    assert "/api/v1/approval-requests?status=pending" in manifest
    assert (
        "/api/v1/flows/executions?limit=10&status=PENDING&status=STARTING"
        "&status=INITIALIZING&status=RUNNING"
    ) in manifest


def test_gateway_refresh_manifest_keeps_only_its_four_reads() -> None:
    paths = overview_reads(
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, tzinfo=timezone.utc),
        "gateway",
    )
    assert len(paths) == 4
    assert all("/account/gateway-usage/" in path for path in paths)
    assert "limit=25" in paths[-1]


@pytest.mark.asyncio
async def test_stream_deadline_includes_queued_and_not_yet_started_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.api.endpoints import overview

    monkeypatch.setattr(overview, "READ_DEADLINE_SECONDS", 0.01)
    app = FastAPI()

    @app.get("/slow/{item}")
    async def slow(item: str) -> None:
        await asyncio.Event().wait()

    request = Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("localhost", 80),
            "scheme": "http",
            "path": "/",
        }
    )
    response = overview.stream_reads(request, [f"/slow/{i}" for i in range(12)])
    lines = [json.loads(line) async for line in response.body_iterator]
    assert len(lines) == 13
    assert all(result["status"] == 503 for result in lines[1:])
    assert app.state.overview_pending_reads == 0
    assert app.state.overview_read_slots._value == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_shell_can_start_while_bootstraps_are_blocked(busy: bool) -> None:
    """Reserve one slot under load and allow four shell reads when idle."""
    from preloop.api.endpoints.overview import overview_shell, stream_reads

    app = FastAPI()
    full = asyncio.Event()
    entered: list[str] = []

    @app.get("/{path:path}")
    async def hold(path: str) -> None:
        entered.append(path)
        if len(entered) == 4:
            full.set()
        await asyncio.Event().wait()

    request = Request(
        {"type": "http", "app": app, "headers": [], "client": ("127.0.0.1", 1234)}
    )
    streams = []
    try:
        if busy:
            for _ in range(2):
                bulk = stream_reads(request, [f"/bulk/{i}" for i in range(12)])
                streams.append(bulk.body_iterator)
                await anext(bulk.body_iterator)
            await asyncio.sleep(0)
        shell = await overview_shell(request, Mock(is_superuser=False))
        streams.append(shell.body_iterator)
        await anext(shell.body_iterator)
        await asyncio.wait_for(full.wait(), timeout=1)
        await asyncio.sleep(0)
        assert len(entered) == 4
        assert entered.count("api/v1/features") == 1
        assert sum(path.startswith("bulk/") for path in entered) == (3 if busy else 0)
    finally:
        for stream in reversed(streams):
            await stream.aclose()
    assert app.state.overview_pending_reads == 0
    assert app.state.overview_read_slots._value == 4
    assert app.state.overview_bulk_slots._value == 3


def test_inventory_flow_selector_only_changes_the_flow_read() -> None:
    """A Classic flow list can omit the unassigned bucket without changing other reads."""
    args = (
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, tzinfo=timezone.utc),
    )
    original = overview_reads(*args)
    selected = overview_reads(*args, attributed_flows_only=True)
    assert selected == [
        path + "&attributed_flows_only=true" if "breakdown=flows" in path else path
        for path in original
    ]


def test_inventory_estimates_are_deferred_only_on_request() -> None:
    """The previous bundle still gets one matching full agent read."""
    args = (
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, tzinfo=timezone.utc),
    )
    previous = overview_reads(*args, attributed_flows_only=True)
    lean = overview_reads(*args, attributed_flows_only=True, defer_agent_estimates=True)
    assert sum(path.endswith("breakdown=agents") for path in previous) == 1
    assert lean == [
        path + "&defer_agent_estimates=true"
        if path.endswith("breakdown=agents")
        else path
        for path in previous
    ]
