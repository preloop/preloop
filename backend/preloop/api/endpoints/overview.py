"""Stream the fixed Overview read set without serial browser round trips."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager, nullcontext
from datetime import datetime, timedelta
from urllib.parse import urlencode
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from preloop.api.auth.jwt import get_current_active_user
from preloop.models.db.session import get_db_session
from preloop.models.models.user import User
from preloop.plugins.base import get_plugin_manager
from preloop.services.configuration_gating import configuration_capabilities
from sqlalchemy.orm import Session


def _release_outer_session(db: Session = Depends(get_db_session)) -> Iterator[None]:
    """Return the auth/plan checkout before streaming independently authorized reads."""
    yield
    db.close()


logger = logging.getLogger(__name__)
MAX_CONCURRENT_READS = 4
MAX_PENDING_READS = 64
READ_DEADLINE_SECONDS = 30.0
# Wait as one manifest, without creating any child requests. Each lane
# dispatches at most 4 manifests × 4 workers within the existing read budget.
MAX_ACTIVE_STREAMS_PER_LANE = 4
MAX_STREAMS_PER_LANE = 64
# These requests have no session, child workers or checked-out connections.
MAX_AUTH_REQUESTS_PER_LANE = 256


class _StreamLane:
    """FIFO admission for one worker's shell or bootstrap streams."""

    def __init__(self) -> None:
        self.active = asyncio.Semaphore(MAX_ACTIVE_STREAMS_PER_LANE)
        self.outstanding = 0

    @asynccontextmanager
    async def admit(self, deadline: float, limit: int) -> AsyncIterator[bool]:
        """Reject overflow and count queue time toward the original deadline."""
        if self.outstanding >= limit or asyncio.get_running_loop().time() >= deadline:
            yield False
            return
        self.outstanding += 1
        try:
            try:
                async with asyncio.timeout_at(deadline):
                    await self.active.acquire()
            except TimeoutError:
                yield False
                return
            try:
                yield True
            finally:
                self.active.release()
        finally:
            self.outstanding -= 1


def _lane(request: Request, name: str) -> _StreamLane:
    """Get one lazily initialized per-worker admission queue."""
    lane = getattr(request.app.state, name, None)
    if lane is None:
        lane = _StreamLane()
        setattr(request.app.state, name, lane)
    return lane


async def _admit_auth(request: Request) -> AsyncIterator[None]:
    """Bound checkouts before FastAPI resolves the shared session dependency."""
    deadline = asyncio.get_running_loop().time() + READ_DEADLINE_SECONDS
    request.state.overview_deadline = deadline
    shell = request.url.path.endswith("/overview/shell")
    name = "overview_shell_auth" if shell else "overview_bulk_auth"
    async with _lane(request, name).admit(
        deadline, MAX_AUTH_REQUESTS_PER_LANE
    ) as admitted:
        if not admitted:
            raise HTTPException(503, "Overview authentication unavailable")
        yield


router = APIRouter(
    dependencies=[
        Depends(_admit_auth, scope="function"),
        Depends(_release_outer_session, scope="function"),
    ]
)


def overview_reads(
    start_date: str,
    prior_start: str,
    prior_end: str,
    now: datetime,
    phase: Literal["full", "gateway"] = "full",
    price_overrides: bool = True,
    attributed_flows_only: bool = False,
    defer_agent_estimates: bool = False,
    rate_limit_totals_only: bool = False,
    defer_flow_breakdown: bool = False,
    lean_lists: bool = False,
) -> list[str]:
    """Build only the reads used by Overview; callers cannot supply paths.

    Args:
        start_date: Window start, ISO.
        prior_start: Prior window start, ISO.
        prior_end: Prior window end, ISO.
        now: Current time.
        phase: ``full`` or ``gateway``.
        defer_agent_estimates: Return subscription counts for Inventory.
        rate_limit_totals_only: Skip unused session, model and snapshot reads.
        lean_lists: Omit unused session previews and approval totals.
        defer_flow_breakdown: Leave Inventory flow spend for its tab.
        attributed_flows_only: Omit the unassigned flow group in Inventory.
        price_overrides: False when the account's plan has no custom model
            prices; the read would only answer 402.

    Returns:
        Read paths, in a fixed order.
    """

    def url(path: str, **params: object) -> str:
        return (
            "/api/v1/" + path + ("?" + urlencode(params, doseq=True) if params else "")
        )

    def iso(value: datetime) -> str:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    summary = "account/gateway-usage/summary"
    gateway_reads = [
        url(summary, start_date=start_date, include_breakdown="false"),
        url(
            summary,
            start_date=prior_start,
            end_date=prior_end,
            include_breakdown="false",
        ),
        url(
            "account/gateway-usage/rate-limits",
            start_date=start_date,
            **({"include_breakdown": "false"} if rate_limit_totals_only else {}),
        ),
    ]
    if phase == "gateway":
        return gateway_reads + [
            url(
                "account/gateway-usage/search",
                start_date=start_date,
                limit=25,
                include_total="false",
            )
        ]

    sessions = {"include_prompt_previews": "false"} if lean_lists else {}
    approvals = {"include_total": "false"} if lean_lists else {}
    # These reads lead the bootstrap queue. Inventory can show identities
    # before the comparison, rate-limit and detailed usage aggregates finish.
    return [
        gateway_reads[0],
        url("agents", status="all", limit=100),
        url("flows/summary"),
        url("ai-models"),
        url("tools/summary"),
        *gateway_reads[1:],
        url(
            "runtime-sessions",
            sort="started",
            start_date=start_date,
            status="all",
            limit=1,
            **sessions,
        ),
        url("approval-requests", limit=100, status="pending", **approvals),
        url("approval-requests", limit=100, **approvals),
        url("fleet/device-fleet"),
        url("users", skip=0, limit=100),
        url("audit-logs/overview", start_date=start_date, exceptions_limit=12),
        url("flows/executions", part="page", limit=100),
        url(
            "account/gateway-usage/search",
            start_date=start_date,
            limit=100,
            include_total="false",
        ),
        url("issues-count"),
        url("trackers"),
        url("auth/api-keys/count"),
        url("mcp-servers"),
        url("ai-models/overview/usage", start_date=start_date),
        url(
            summary,
            start_date=start_date,
            include_breakdown="true",
            breakdown=["models", "tool_invocations", "days"]
            if defer_flow_breakdown
            else ["models", "flows", "tool_invocations", "days"],
            **(
                {"attributed_flows_only": "true"}
                if attributed_flows_only and not defer_flow_breakdown
                else {}
            ),
        ),
        url(
            summary,
            start_date=start_date,
            include_breakdown="true",
            breakdown=["agents"],
            **({"defer_agent_estimates": "true"} if defer_agent_estimates else {}),
        ),
        url("budget/policies"),
        url("account/gateway-usage/search", limit=12, include_total="false"),
        url("flows/executions", part="page", limit=25, status="FAILED"),
        url(
            "runtime-sessions",
            start_date=iso(now - timedelta(days=7)),
            status="all",
            limit=100,
            **sessions,
        ),
        url("policies/notices/summary", days=7, include_blocks="true"),
        url("attention/extension-items", include_delivery_reports="true"),
        url(
            summary,
            start_date=iso(now - timedelta(days=30)),
            include_breakdown="true",
            breakdown=["models"],
        ),
        *(
            [url("billing/cost/pricing-overrides", active_only="true")]
            if price_overrides
            else []
        ),
        url("attention/spend-outliers"),
        url("attention/dismissals"),
    ]


def price_overrides_readable(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> bool:
    """Whether the account's plan has custom model prices to read.

    Args:
        current_user: The signed-in user.
        db: Database session.

    Returns:
        False on a plan without them, so Overview does not ask and get 402.
    """
    return configuration_capabilities(db, str(current_user.account_id))[
        "custom_model_prices"
    ]


@router.get(
    "/overview/bootstrap",
    dependencies=[Depends(get_current_active_user)],
    response_class=StreamingResponse,
    responses={200: {"content": {"application/x-ndjson": {}}}},
)
async def overview_bootstrap(
    request: Request,
    start_date: datetime,
    prior_start: datetime,
    prior_end: datetime,
    now: datetime,
    phase: Literal["full", "gateway"] = "full",
    price_overrides: bool = Depends(price_overrides_readable),
    attributed_flows_only: bool = False,
    defer_agent_estimates: bool = False,
    rate_limit_totals_only: bool = False,
    defer_flow_breakdown: bool = False,
    lean_lists: bool = False,
) -> StreamingResponse:
    """Stream independently authorized results, with no cross-request cache.

    Every read traverses its ordinary route and dependency chain, including
    tenant filters, permissions and licensed capabilities. The manifest is
    fixed, read-only and bounded. No URL or method is accepted from a caller.
    """

    def iso(value: datetime) -> str:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    paths = overview_reads(
        iso(start_date),
        iso(prior_start),
        iso(prior_end),
        now,
        phase,
        price_overrides=price_overrides,
        attributed_flows_only=attributed_flows_only,
        defer_agent_estimates=defer_agent_estimates,
        rate_limit_totals_only=rate_limit_totals_only,
        defer_flow_breakdown=defer_flow_breakdown,
        lean_lists=lean_lists,
    )
    return stream_reads(request, paths)


@router.get(
    "/overview/shell",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/x-ndjson": {}}}},
)
async def overview_shell(
    request: Request,
    current_user: User = Depends(get_current_active_user),
) -> StreamingResponse:
    """Read the Overview shell in parallel without cross-user caching.

    The update and licence states are instance-admin reads; other users would
    get a 403 on every refresh, so they are only in the manifest of people who
    can read them. Usage nudges exist only with the billing plugin.
    """
    installed = get_plugin_manager().get_enabled_features()["features"]
    paths = [
        "features",
        "auth/users/me",
        *(["version/status", "licence/status"] if current_user.is_superuser else []),
        *(["billing/nudges"] if installed.get("billing") is True else []),
        "approval-bypasses/status",
        "account/kill-switch/status",
        "approval-requests?status=pending",
        "account/runner-compliance/me",
        "me/memberships",
        "flows/executions?limit=10&status=PENDING&status=STARTING&status=INITIALIZING&status=RUNNING",
    ]
    return stream_reads(request, ["/api/v1/" + path for path in paths], shell=True)


def stream_reads(
    request: Request, paths: list[str], *, shell: bool = False
) -> StreamingResponse:
    """Dispatch a server-owned manifest through ordinary route dependencies."""
    # Forward authentication, never hop-by-hop or caller-controlled routing.
    headers = {
        name: request.headers[name]
        for name in ("authorization", "cookie")
        if name in request.headers
    }

    def unavailable(path: str) -> dict[str, object]:
        return {
            "url": path,
            "status": 503,
            "body": '{"detail":"Overview input unavailable"}',
            "headers": {"content-type": "application/json"},
        }

    async def stream() -> AsyncIterator[str]:
        deadline = getattr(
            request.state,
            "overview_deadline",
            asyncio.get_running_loop().time() + READ_DEADLINE_SECONDS,
        )
        name = "overview_shell_lane" if shell else "overview_bulk_lane"
        async with _lane(request, name).admit(
            deadline, MAX_STREAMS_PER_LANE
        ) as admitted:
            if not admitted:
                yield json.dumps({"paths": paths}) + "\n"
                for path in paths:
                    yield json.dumps(unavailable(path)) + "\n"
                return
            async with aclosing(dispatch(deadline)) as lines:
                async for line in lines:
                    yield line

    async def dispatch(deadline: float) -> AsyncGenerator[str, None]:
        transport = httpx.ASGITransport(
            app=request.app,
            raise_app_exceptions=False,
            client=(request.client.host, request.client.port)
            if request.client
            else ("127.0.0.1", 0),
        )
        semaphore = getattr(request.app.state, "overview_read_slots", None)
        if semaphore is None:
            semaphore = asyncio.Semaphore(MAX_CONCURRENT_READS)
            request.app.state.overview_read_slots = semaphore
        # A long bootstrap can hold every slot until its deadline. Admit
        # bulk reads through a smaller gate *before* the shared semaphore
        # so the shell can start immediately, or use all four slots if idle.
        bulk = getattr(request.app.state, "overview_bulk_slots", None)
        if bulk is None:
            bulk = asyncio.Semaphore(MAX_CONCURRENT_READS - 1)
            request.app.state.overview_bulk_slots = bulk
        # Keep room for one shell's workers in the pending queue as well.
        limit = MAX_PENDING_READS if shell else MAX_PENDING_READS - MAX_CONCURRENT_READS
        async with httpx.AsyncClient(
            transport=transport, base_url=str(request.base_url), headers=headers
        ) as client:

            async def read(path: str) -> dict[str, object]:
                pending = getattr(request.app.state, "overview_pending_reads", 0)
                if pending >= limit:
                    return unavailable(path)
                request.app.state.overview_pending_reads = pending + 1
                try:
                    # Queue time counts too: a saturated worker must not keep
                    # browser loads and authentication sessions alive forever.
                    async with asyncio.timeout_at(deadline):
                        async with nullcontext() if shell else bulk, semaphore:
                            response = await client.get(path)
                    return {
                        "url": path,
                        "status": response.status_code,
                        "body": response.text,
                        "headers": {
                            name: response.headers[name]
                            for name in (
                                "content-type",
                                "retry-after",
                                "preloop-refusal",
                                "www-authenticate",
                            )
                            if name in response.headers
                        },
                    }
                except (httpx.HTTPError, TimeoutError):
                    return unavailable(path)
                except Exception:
                    logger.error("Overview input failed")
                    return unavailable(path)
                finally:
                    request.app.state.overview_pending_reads -= 1

            remaining = iter(paths)
            completed: asyncio.Queue[dict[str, object]] = asyncio.Queue(
                maxsize=MAX_CONCURRENT_READS
            )

            async def worker() -> None:
                for path in remaining:
                    await completed.put(await read(path))

            # Lazy admission keeps simultaneous page loads from enqueuing
            # their entire manifests ahead of other users.
            tasks = [
                asyncio.create_task(worker())
                for _ in range(min(MAX_CONCURRENT_READS, len(paths)))
            ]
            try:
                yield json.dumps({"paths": paths}) + "\n"
                for _ in paths:
                    yield json.dumps(await completed.get()) + "\n"
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
