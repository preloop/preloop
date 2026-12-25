"""The Overview transport preserves independent route authorization."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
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
async def test_shell_reads_instance_state_only_for_instance_admins(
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
    assert ("/api/v1/licence/status" in manifest) is listed
    assert "/api/v1/approval-requests?status=pending" in manifest
    assert (
        "/api/v1/flows/executions?limit=10&status=PENDING&status=STARTING"
        "&status=INITIALIZING&status=RUNNING"
    ) in manifest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("features", "listed"),
    [({}, False), ({"billing": False}, False), ({"billing": True}, True)],
)
async def test_shell_reads_nudges_only_with_the_billing_plugin(
    features: dict[str, bool], listed: bool
) -> None:
    """Without the plugin there is no such route, and asking it answered 404."""
    from preloop.api.endpoints.overview import overview_shell

    request = Request({"type": "http", "app": FastAPI(), "headers": [], "client": None})
    manager = Mock()
    manager.get_enabled_features.return_value = {"features": features}
    with patch(
        "preloop.api.endpoints.overview.get_plugin_manager", return_value=manager
    ):
        shell = await overview_shell(request, Mock(is_superuser=False))
    manifest = json.loads(await anext(shell.body_iterator))["paths"]
    await shell.body_iterator.aclose()
    assert ("/api/v1/billing/nudges" in manifest) is listed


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


def test_deferred_flow_breakdown_preserves_every_other_overview_read() -> None:
    """A new client selects the lean breakdown. Legacy selectors stay intact."""
    args = (
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, tzinfo=timezone.utc),
    )
    previous = overview_reads(
        *args, attributed_flows_only=True, defer_agent_estimates=True
    )
    lean = overview_reads(
        *args,
        attributed_flows_only=True,
        defer_agent_estimates=True,
        defer_flow_breakdown=True,
    )
    assert sum("breakdown=flows" in path for path in previous) == 1
    assert lean == [
        path.replace("&breakdown=flows", "").replace("&attributed_flows_only=true", "")
        for path in previous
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


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["shell", "bootstrap"])
async def test_outer_checkout_released_before_first_read(route: str) -> None:
    """A stream waiting for child requests must not hold its own connection."""
    from preloop.models.db.session import get_db_session

    app = FastAPI()
    session = Mock()
    observed = []

    def authenticated(db: object = Depends(get_db_session)) -> SimpleNamespace:
        assert db is session
        return SimpleNamespace(is_superuser=False)

    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_current_active_user] = authenticated
    app.dependency_overrides[price_overrides_readable] = lambda: True
    app.include_router(router, prefix="/api/v1")

    @app.get("/api/v1/{path:path}")
    async def nested(path: str) -> None:
        observed.append(session.close.called)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.get(f"/api/v1/overview/{route}", params=PARAMS)
    assert response.status_code == 200
    assert observed and all(observed)


@pytest.mark.asyncio
async def test_bounded_burst_returns_each_manifest_and_prioritizes_shell() -> None:
    """Bulk work beyond the former 15-stream cliff waits without holding a slot."""
    from preloop.api.endpoints.overview import stream_reads

    app = FastAPI()
    release = asyncio.Event()
    entered = asyncio.Event()
    starts: list[int] = []

    @app.get("/bulk/{stream}/{item}")
    async def bulk(stream: int, item: int) -> None:
        starts.append(stream)
        if len(starts) == 3:
            entered.set()
        await release.wait()

    @app.get("/shell")
    async def shell() -> None:
        return None

    request = Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "scheme": "http",
            "path": "/",
            "server": ("localhost", 80),
        }
    )

    async def consume(paths: list[str], shell: bool = False) -> list[int]:
        iterator = stream_reads(request, paths, shell=shell).body_iterator
        lines = [json.loads(line) async for line in iterator]
        assert lines[0]["paths"] == paths
        assert sorted(line["url"] for line in lines[1:]) == sorted(paths)
        return [line["status"] for line in lines[1:]]

    tasks = [
        asyncio.create_task(consume([f"/bulk/{index}/{i}" for i in range(4)]))
        for index in range(24)
    ]
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert await asyncio.wait_for(consume(["/shell"], shell=True), 2) == [200]
        assert app.state.overview_pending_reads <= 60
    finally:
        release.set()
        results = await asyncio.gather(*tasks)
    assert results == [[200] * 4] * 24
    assert app.state.overview_pending_reads == 0


@pytest.mark.asyncio
async def test_stream_admission_is_fifo_bounded_and_cancel_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Queued streams use no read slot and cannot exceed the queue or deadline."""
    from preloop.api.endpoints import overview

    monkeypatch.setattr(overview, "MAX_ACTIVE_STREAMS_PER_LANE", 1)
    monkeypatch.setattr(overview, "MAX_STREAMS_PER_LANE", 3)
    app = FastAPI()
    entered = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    @app.get("/{label}")
    async def hold(label: str) -> None:
        calls.append(label)
        entered.set()
        await release.wait()

    request = Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "scheme": "http",
            "path": "/",
            "server": ("localhost", 80),
        }
    )

    async def read(label: str) -> int:
        response = overview.stream_reads(request, [f"/{label}"])
        lines = [json.loads(line) async for line in response.body_iterator]
        assert len(lines) == 2
        return lines[1]["status"]

    first = asyncio.create_task(read("first"))
    await asyncio.wait_for(entered.wait(), 2)
    second = asyncio.create_task(read("second"))
    canceled = asyncio.create_task(read("canceled"))
    await asyncio.sleep(0)
    try:
        assert app.state.overview_pending_reads == 1
        assert await asyncio.wait_for(read("excess"), 1) == 503
        canceled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await canceled
        assert app.state.overview_bulk_lane.outstanding == 2
        with monkeypatch.context() as override:
            override.setattr(overview, "READ_DEADLINE_SECONDS", 0.01)
            assert await asyncio.wait_for(read("expired"), 1) == 503
        assert app.state.overview_bulk_lane.outstanding == 2
        assert calls == ["first"]
        third = asyncio.create_task(read("third"))
    finally:
        release.set()
        assert await first == 200
        assert await second == 200
    assert await third == 200
    assert calls == ["first", "second", "third"]
    assert app.state.overview_bulk_lane.outstanding == 0
    assert app.state.overview_pending_reads == 0


@pytest.mark.asyncio
async def test_authentication_bound_precedes_db_checkout_and_reserves_shell() -> None:
    """A login burst cannot exhaust the worker pool before stream admission."""
    from preloop.models.db.session import get_db_session

    app = FastAPI()
    gate = asyncio.Event()
    entered = asyncio.Event()
    active = 0
    peak = 0

    async def session() -> Mock:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        if active == 4:
            entered.set()

        def release() -> None:
            nonlocal active
            active -= 1

        return Mock(close=release)

    async def identity(
        request: Request, db: object = Depends(get_db_session)
    ) -> SimpleNamespace:
        if request.url.path.endswith("bootstrap"):
            await gate.wait()
        return SimpleNamespace(is_superuser=False)

    app.dependency_overrides[get_db_session] = session
    app.dependency_overrides[get_current_active_user] = identity
    app.dependency_overrides[price_overrides_readable] = lambda: True
    app.include_router(router, prefix="/api/v1")

    @app.get("/api/v1/{path:path}")
    async def child(path: str) -> None:
        return None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        requests = [
            asyncio.create_task(
                client.get(
                    "/api/v1/overview/bootstrap", params={**PARAMS, "phase": "gateway"}
                )
            )
            for _ in range(12)
        ]
        try:
            await asyncio.wait_for(entered.wait(), 2)
            result = await asyncio.wait_for(client.get("/api/v1/overview/shell"), 2)
            assert result.status_code == 200
        finally:
            gate.set()
            responses = await asyncio.gather(*requests)
    assert all(r.status_code == 200 for r in responses)
    assert peak == 5
    assert active == 0


def test_rate_limit_totals_only_for_updated_overview() -> None:
    """Both phases request just totals when the dashboard opts in."""
    args = (
        PARAMS["start_date"],
        PARAMS["prior_start"],
        PARAMS["prior_end"],
        datetime(2026, 10, 28, tzinfo=timezone.utc),
    )
    for phase in ("full", "gateway"):
        original = overview_reads(*args, phase=phase)
        lean = overview_reads(*args, phase=phase, rate_limit_totals_only=True)
        assert sum("/rate-limits?" in path for path in original) == 1
        assert lean == [
            path + "&include_breakdown=false" if "/rate-limits?" in path else path
            for path in original
        ]


def test_lean_lists_preserve_all_overview_selectors() -> None:
    """Only session previews and approval totals change in the full phase."""
    args = ("start", "prior", "end", datetime.now(timezone.utc))
    original = overview_reads(*args)
    expected = [
        path + "&include_prompt_previews=false"
        if path.startswith("/api/v1/runtime-sessions?")
        else path + "&include_total=false"
        if path.startswith("/api/v1/approval-requests?")
        else path
        for path in original
    ]
    assert len(set(expected) - set(original)) == 4
    assert overview_reads(*args, lean_lists=True) == expected
    assert overview_reads(*args, phase="gateway", lean_lists=True) == overview_reads(
        *args, phase="gateway"
    )
