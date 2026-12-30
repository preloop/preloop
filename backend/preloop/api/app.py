"""FastAPI application for Preloop.

This FastAPI application provides HTTP endpoints for authentication and management
of issue tracking systems.
"""

import asyncio
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncGenerator, Optional
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.exception_handlers import http_exception_handler
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError as SQLAlchemyIntegrityError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from sqlalchemy.exc import TimeoutError as SQLAlchemyPoolTimeout
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp
from starlette.websockets import WebSocketState

from preloop import __version__
from preloop.api.loop_safety import exempt_startup_objects_from_gc
from preloop.api.middleware.cli_checkin import CliCheckinReleaseMiddleware
from preloop.api.middleware.read_admission import (
    REFUSAL_HEADER,
    ReadAdmissionMiddleware,
    read_admission_limit,
)
from preloop.api.middleware.server_version import ServerVersionMiddleware
from preloop.api.permission_check_monitor import PermissionCheckMiddleware
from preloop.config import settings
from preloop.utils.exception_frames import exception_frames
from preloop.utils.integrity_errors import (
    FOREIGN_KEY_VIOLATION,
    integrity_error_diagnostics,
)
from preloop.models.db.request_pool import refuse_checkout_waits_on_this_loop
from preloop.models.db.session import async_db_pool_scope, get_db_session
from preloop.models.db.setup import setup_database
from preloop.models.sentry import init_sentry
from preloop.services.api_usage_recorder import (
    ApiUsageRecord,
    record_api_usage,
    shutdown_api_usage_recorder,
    usage_logging_enabled,
)
from preloop.services.api_traffic_recorder import shutdown_api_traffic_recorder
from preloop.services.litellm_cost_map import pin_local_litellm_cost_map
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.sync.services.event_bus import close_nats, connect_nats  # NATS integration

if TYPE_CHECKING:
    from preloop.services.contribution_adapters import Adapters

# Pin before create_app's role-gated imports can pull litellm.
pin_local_litellm_cost_map()

# Enterprise endpoints are loaded exclusively via the plugin system.


logger = logging.getLogger(__name__)

# ``scripts/`` lives at the OSS repo root. ``python -m preloop.server`` from
# ``backend/`` (CI e2e, local compose) only puts ``backend/`` on sys.path, so
# ``from scripts.init_test_data`` fails unless we add the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _ensure_repo_root_on_sys_path() -> None:
    """Make ``scripts.init_test_data`` importable when cwd is ``backend/``.

    Guard on the seeder file so a packaged/wheel install (where
    ``parents[3]`` is not the checkout) does not put ``lib/python3.x`` on
    the path. Append rather than prepend so checkout top-level names
    (``assets``, ``cli``, ``docs``, ``frontend``, ``helm``, ...) cannot
    shadow site-packages for the lifetime of the process.
    """
    if not (_REPO_ROOT / "scripts" / "init_test_data.py").is_file():
        return
    root = str(_REPO_ROOT)
    if root not in sys.path:
        sys.path.append(root)


def _diagnostic_path(path: str) -> str:
    """Keep the invitation proof out of profiles, usage and exception reports."""
    prefix = "/api/v1/invitations/public/"
    return prefix + "{token}" if path.startswith(prefix) else path


class PyinstrumentMiddleware(BaseHTTPMiddleware):
    """Middleware to profile requests using pyinstrument."""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        """Process a request and profile it.
        Args:
            request: The request to process.
            call_next: The next middleware to call.
        Returns:
            The response from the next middleware.
        """
        profiling_enabled = os.getenv("PROFILING_ENABLED", "false").lower() == "true"
        if not profiling_enabled or not request.url.path.startswith("/api/v1"):
            return await call_next(request)

        from pyinstrument import Profiler

        profiler = Profiler()
        start_time = time.time()

        profiler.start()
        response = await call_next(request)
        profiler.stop()

        duration = time.time() - start_time

        # Ensure the profiling directory exists
        output_dir = Path("/tmp/profiling")
        output_dir.mkdir(exist_ok=True)

        # Generate a unique filename
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        path_slug = _diagnostic_path(request.url.path).replace("/", "_").strip("_")
        filename_base = f"{timestamp}_{request.method}_{path_slug}"

        # Save HTML report
        html_path = output_dir / f"{filename_base}.html"
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(profiler.output_html())

        # Save speedscope report
        from pyinstrument.renderers import SpeedscopeRenderer

        speedscope_path = output_dir / f"{filename_base}.speedscope.json"
        renderer = SpeedscopeRenderer()
        with open(speedscope_path, "w", encoding="utf-8") as f:
            f.write(renderer.render(profiler.last_session))

        logger.info(
            f"Profiled request {request.method} {_diagnostic_path(request.url.path)} in {duration:.4f}s. "
            f"Reports saved to {html_path} and {speedscope_path}"
        )

        return response


_ISSUE_COLLECTION_PATH = "/api/v1/issues"


def api_usage_action_type(method: str, path: str) -> Optional[str]:
    """Classify issue create, update and delete usage.

    ``create_issue`` is only ``POST /api/v1/issues``. A POST whose path
    merely contains ``/issues`` (a comment, a lifecycle call, a search)
    is not issue creation. Item updates and deletes are ``PUT``,
    ``PATCH`` or ``DELETE`` on a path under ``/api/v1/issues/``.

    Args:
        method: HTTP method.
        path: Request path, without the query string.

    Returns:
        The usage action, or None when this request is not that kind of
        issue mutation.
    """
    normalized = path.rstrip("/") or "/"
    if method == "POST" and normalized == _ISSUE_COLLECTION_PATH:
        return "create_issue"
    if not normalized.startswith(f"{_ISSUE_COLLECTION_PATH}/"):
        return None
    if method in ("PUT", "PATCH"):
        return "update_issue"
    if method == "DELETE":
        return "delete_issue"
    return None


def _route_template(request: Request) -> str:
    """Return the matched route template, never the raw path."""
    route = request.scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    if isinstance(template, str) and template:
        return template[:255]
    from preloop.api.traffic_attribution import route_template
    from preloop.services.api_traffic_recorder import UNMATCHED_ROUTE

    recorded = route_template(request)
    if recorded:
        return recorded[:255]

    return UNMATCHED_ROUTE


def _record_traffic(
    request: Request, start_time: datetime, started: float, status_code: int
) -> None:
    """Count one finished request for every credential kind and status."""
    if not usage_logging_enabled():
        return
    from preloop.api.traffic_attribution import (
        is_empty_after_create,
        reason_code,
        traffic_principal,
    )
    from preloop.services.api_traffic_recorder import (
        TrafficSample,
        get_api_traffic_recorder,
    )

    get_api_traffic_recorder().record(
        TrafficSample(
            started_at=start_time,
            principal=traffic_principal(request),
            method=request.method[:10],
            route_template=_route_template(request),
            status_code=status_code,
            duration_ms=int((time.perf_counter() - started) * 1000),
            reason_code=reason_code(request),
            empty_after_create=is_empty_after_create(request),
        )
    )


_CONSOLE_POLL_PATHS = frozenset(
    {
        "/api/v1/approval-requests",
        "/api/v1/account/gateway-usage/summary",
        "/api/v1/runner-notices",
        "/api/v1/approval-bypasses/status",
        "/api/v1/account/kill-switch/status",
    }
)


def is_console_poll(request: Request) -> bool:
    """Identify session reads counted only in the traffic rollup.

    Authentication identifies the principal during dispatch. A bearer header
    alone cannot distinguish a console session from a key or agent.
    """
    from preloop.api.traffic_attribution import traffic_principal

    return (
        request.method == "GET"
        and request.url.path.rstrip("/") in _CONSOLE_POLL_PATHS
        and traffic_principal(request).kind == "session"
    )


class ApiUsageMiddleware(BaseHTTPMiddleware):
    """Middleware to track API usage."""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        """Process a request and track API usage.

        Args:
            request: The request to process.
            call_next: The next middleware to call.

        Returns:
            The response from the next middleware.
        """
        # Skip tracking for non-api routes
        path = _diagnostic_path(request.url.path)

        if (
            not path.startswith("/api/v1")
            or path.startswith("/api/v1/health")
            or path.startswith("/api/v1/billing/plans")
            or path.startswith("/api/v1/billing/create-checkout-session")
            or path.startswith("/api/v1/billing/webhooks")
            or path.startswith("/api/v1/ai-models/providers/")
        ):
            return await call_next(request)

        start_time = datetime.now(timezone.utc)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # The exception still propagates to the server error handler;
            # count it as the 500 the client receives.
            _record_traffic(request, start_time, started, 500)
            raise
        _record_traffic(request, start_time, started, response.status_code)
        duration = (datetime.now(timezone.utc) - start_time).total_seconds()

        # Log slow requests (> 500ms) for performance monitoring
        if duration > 0.5:
            logger.warning(
                f"[SlowRequest] {request.method} {path} took {duration:.2f}s "
                f"(status: {response.status_code})"
            )

        if is_console_poll(request):
            return response

        # Extract tracking information
        method = request.method
        status_code = response.status_code
        # create_issue is the collection route only. Nested POSTs such as
        # comments must not be counted as issue creation.
        action_type = api_usage_action_type(method, path)

        # Get user_id from auth token if available
        user_id = None
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            from uuid import UUID

            from preloop.api.auth.jwt import decode_token

            try:
                token = auth_header.replace("Bearer ", "")
                token_data = decode_token(token)
                # user_id is stored in the "sub" field of the token
                user_id_str = getattr(token_data, "sub", None)
                if user_id_str:
                    user_id = UUID(user_id_str)
            except Exception:
                # Ignore errors in token decoding
                pass

        # Usage rows go to a bounded background queue that drops (and counts)
        # rather than queueing behind a slow or saturated database. Telemetry
        # about requests must never be able to hurt the requests themselves.
        if user_id and status_code < 500:  # Only log successful API calls
            record_api_usage(
                ApiUsageRecord(
                    user_id=user_id,
                    endpoint=path,
                    method=method,
                    status_code=status_code,
                    duration=duration,
                    action_type=action_type,
                    timestamp=start_time,
                )
            )

        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application resources on the loop that serves requests."""
    with refuse_checkout_waits_on_this_loop():
        async with async_db_pool_scope(), _app_lifespan(app):
            yield


@asynccontextmanager
async def _app_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Startup logic
    logger.info("Starting up application and database...")
    from preloop.agents.images import warn_codex_image_tag_once

    warn_codex_image_tag_once()
    service_role = os.getenv("PRELOOP_SERVICE_ROLE", "all").lower()
    is_testing = os.getenv("TESTING") == "true"
    is_api_role = service_role in {"all", "api"}
    is_gateway_role = service_role in {"all", "gateway", "chat"}

    # Initialize Sentry if DSN is configured
    init_sentry()

    # Stamp LiteLLM env defaults before any httpx client is cached so
    # provider dashboards do not attribute traffic to LiteLLM.
    from preloop.services.litellm_routing import ensure_preloop_client_identity

    ensure_preloop_client_identity()

    # Register the vendored model-price catalog so gateway cost estimates are
    # deterministic per release (independent of the installed litellm version).
    # load_catalog() already handles missing/corrupt files; this catch is only
    # for an unavailable module so unexpected errors still fail startup.
    try:
        from preloop.services.model_price_catalog import load_catalog

        load_catalog()
    except ImportError:
        logger.error("Model price catalog load failed; using litellm defaults")

    # Initialize database connection and optionally create tables.
    logger.info("Setting up database connection...")
    try:
        # Check if running in test mode or if INIT_DB is set
        init_db = os.getenv("INIT_DB", "false").lower() == "true"
        if init_db and is_api_role:
            logger.info("Initializing database schema...")
            database_url = os.getenv(
                "DATABASE_URL",
                "postgresql+psycopg://user:password@db:5432/preloop",
            )
            setup_database(database_url)
            logger.info("Database schema initialized.")
        elif init_db:
            logger.info(
                "Skipping database schema initialization for %s role.",
                service_role,
            )
        else:
            logger.info("Skipping database schema initialization (INIT_DB not true).")

        # Check if test data initialization is enabled
        if os.getenv("INIT_TEST_DATA", "false").lower() == "true" and is_api_role:
            logger.info("Initializing test data...")
            # Await the coroutine directly: the CLI wrapper (main) calls
            # asyncio.run(), which raises inside this already-running lifespan
            # loop. Schema setup is the INIT_DB branch's job (or the caller's,
            # e.g. CI's init_db.py); seeding legitimately assumes it happened.
            _ensure_repo_root_on_sys_path()
            from scripts.init_test_data import create_test_data  # type: ignore

            await create_test_data()
            logger.info("Test data initialization complete.")
        elif os.getenv("INIT_TEST_DATA", "false").lower() == "true":
            logger.info("Skipping test data initialization for %s role.", service_role)

    except Exception as e:
        logger.error(f"Database setup failed: {type(e).__name__}")
        raise RuntimeError("Database setup failed") from e

    # Connect to NATS (skip in testing mode)
    if not is_testing and (is_api_role or is_gateway_role):
        logger.info("Connecting to NATS...")
        try:
            await connect_nats()
            app.state.nats_connected = True
            logger.info("NATS connection established.")
        except Exception as e:
            logger.error(f"NATS connection failed: {type(e).__name__}")
            raise RuntimeError("NATS connection failed") from e

        # Start the NATS consumer for WebSocket broadcasting only on the core API.
    if not is_testing and is_api_role:
        from preloop.services.websocket_manager import manager, nats_consumer

        # Start the NATS consumer as a background task
        loop = asyncio.get_event_loop()
        app.state.nats_consumer_task = loop.create_task(nats_consumer(manager))
        logger.info("NATS consumer for WebSockets started.")
    else:
        logger.info("Skipping NATS WebSocket consumer for %s role.", service_role)

    # Start the execution monitor for cleaning up stale executions (skip in testing mode)
    execution_monitor = None
    if not is_testing and is_api_role:
        from preloop.services.contribution_status import monitor_check
        from preloop.services.execution_monitor import get_execution_monitor

        execution_monitor = get_execution_monitor()
        execution_monitor.contribution_check = monitor_check(app)
        await execution_monitor.start()
        logger.info("Execution monitor started.")
    else:
        logger.info("Skipping execution monitor for %s role.", service_role)

    # Start the DB pool monitor (skip in testing mode): pool gauges plus a
    # WARNING log when either engine's checked-out connections near the
    # ceiling, so pool saturation is visible before requests start timing
    # out. Runs on every role; gated by DB_MONITORING_ENABLED.
    db_pool_monitor = None
    if not is_testing:
        from preloop.services.db_pool_monitor import (
            db_monitoring_enabled,
            get_db_pool_monitor,
        )

        if db_monitoring_enabled():
            db_pool_monitor = get_db_pool_monitor()
            await db_pool_monitor.start()
            logger.info("DB pool monitor started.")
        else:
            logger.info("DB pool monitor disabled via DB_MONITORING_ENABLED.")

    owner_consent_notifications = None
    if not is_testing and is_api_role:
        from preloop.services.owner_consent import retry_owner_notifications

        owner_consent_notifications = asyncio.create_task(retry_owner_notifications())

    # Start the optimization-job recovery sweeper (skip in testing mode). It
    # runs one sweep immediately, recovering jobs abandoned by the previous
    # process, then every couple of minutes.
    optimization_job_sweeper = None
    if not is_testing and is_api_role:
        from preloop.services.session_optimization_jobs import (
            get_optimization_job_sweeper,
        )

        optimization_job_sweeper = get_optimization_job_sweeper()
        await optimization_job_sweeper.start()
        logger.info("Optimization job sweeper started.")
    else:
        logger.info("Skipping optimization job sweeper for %s role.", service_role)

    # Start the retention purge sweeper (skip in testing mode). Off the
    # request path by construction, and it sleeps before its first pass rather
    # than deleting on boot: a crash loop must not turn into a delete loop.
    # Disabled unless RETENTION_PURGE_ENABLED is set, so an upgrade never
    # silently starts removing audit history.
    retention_purge_sweeper = None
    if not is_testing and is_api_role and settings.retention_purge_enabled:
        from preloop.services.retention_purge import get_retention_purge_sweeper

        retention_purge_sweeper = get_retention_purge_sweeper()
        await retention_purge_sweeper.start()
        logger.info("Retention purge sweeper started.")
    else:
        logger.info(
            "Retention purge sweeper not started (enabled=%s, role=%s).",
            settings.retention_purge_enabled,
            service_role,
        )

    # Purge discovery candidates unseen for 90 days. Always on: the window
    # is part of the discovery reporting privacy promise, not an opt-in.
    discovery_candidate_purge_sweeper = None
    if not is_testing and is_api_role:
        from preloop.services.discovery_candidate_purge import (
            get_discovery_candidate_purge_sweeper,
        )

        discovery_candidate_purge_sweeper = get_discovery_candidate_purge_sweeper()
        await discovery_candidate_purge_sweeper.start()

    # Record MCP sign-ins that the provider never returned. Always on: the
    # audit row and the administrator's notice depend on it.
    mcp_sign_in_expiry_sweeper = None
    if not is_testing and is_api_role:
        from preloop.services.mcp_sign_in_expiry import (
            get_mcp_sign_in_expiry_sweeper,
        )

        mcp_sign_in_expiry_sweeper = get_mcp_sign_in_expiry_sweeper()
        await mcp_sign_in_expiry_sweeper.start()

    # Start the scheduled issue cost rebuild (skip in testing mode). It records
    # finished executions that no terminal hook recorded and refreshes issue
    # estimates. Idempotent, additive and per-account locked, so several API
    # replicas running it at once is safe.
    issue_cost_rebuild_sweeper = None
    if not is_testing and is_api_role and settings.issue_cost_rebuild_enabled:
        from preloop.services.issue_cost_rebuild_sweeper import (
            get_issue_cost_rebuild_sweeper,
        )

        issue_cost_rebuild_sweeper = get_issue_cost_rebuild_sweeper()
        await issue_cost_rebuild_sweeper.start()
    else:
        logger.info(
            "Issue cost rebuild sweeper not started (enabled=%s, role=%s).",
            settings.issue_cost_rebuild_enabled,
            service_role,
        )

    # End runner-hosted remote sessions whose runner stayed offline past the
    # idle timeout (#1482). Idempotent, so every API replica may run it.
    runner_session_sweeper = None
    if not is_testing and is_api_role:
        from preloop.services.runner_session_sweeper import (
            get_runner_session_sweeper,
        )

        runner_session_sweeper = get_runner_session_sweeper()
        await runner_session_sweeper.start()

    # Convert Anthropic usage rows that pods on the previous release wrote
    # while migration 20261106_anthropic_cache_input was rolling out (#1955).
    # One idempotent pass, a delay after startup, on every API replica.
    anthropic_cache_input_repair = None
    if not is_testing and is_api_role:
        from preloop.services.anthropic_cache_input_repair import (
            AnthropicCacheInputRepair,
        )

        anthropic_cache_input_repair = AnthropicCacheInputRepair()
        await anthropic_cache_input_repair.start()

    readiness_sweeper = None
    if not is_testing and is_api_role and settings.ticket_readiness_enabled:
        from preloop.services.readiness.scheduler import ReadinessSweeper

        readiness_sweeper = ReadinessSweeper()
        await readiness_sweeper.start()

    # Start the session search backfill sweeper (skip in testing mode). It
    # walks existing session history into the search corpus, newest first,
    # inside a row and wall-clock budget. Disabled unless
    # SESSION_SEARCH_BACKFILL_ENABLED is set: reaching back through every
    # account's history is an operator decision, not an upgrade side effect.
    session_search_backfill_sweeper = None
    if not is_testing and is_api_role and settings.session_search_backfill_enabled:
        from preloop.services.session_search_backfill import (
            get_session_search_backfill_sweeper,
        )

        session_search_backfill_sweeper = get_session_search_backfill_sweeper()
        await session_search_backfill_sweeper.start()
        logger.info("Session search backfill sweeper started.")
    else:
        logger.info(
            "Session search backfill sweeper not started (enabled=%s, role=%s).",
            settings.session_search_backfill_enabled,
            service_role,
        )

    # Start the audit chain sealer (skip in testing mode). It chains audit
    # rows written since the last pass. Off the request path on purpose: the
    # alternative is a per-account lock held for the duration of every audited
    # action. See preloop.services.audit_chain for why (issue #558).
    audit_chain_sealer = None
    if not is_testing and is_api_role and settings.audit_chain_enabled:
        from preloop.services.audit_chain import get_audit_chain_sealer

        audit_chain_sealer = get_audit_chain_sealer()
        await audit_chain_sealer.start()
        logger.info("Audit chain sealer started.")
    else:
        logger.info(
            "Audit chain sealer not started (enabled=%s, role=%s).",
            settings.audit_chain_enabled,
            service_role,
        )

    notification_worker = None
    budget_delivery = None
    if not is_testing and is_api_role:
        from preloop.services.budget_delivery import deliver_notices

        from preloop.services.notification_dispatch import recover

        notification_worker = asyncio.create_task(recover())
        budget_delivery = asyncio.create_task(deliver_notices())

    # Start the webhook delivery worker (skip in testing mode). Outbound
    # deliveries never run on the request path; this drains the outbox.
    webhook_delivery_worker = None
    if not is_testing and is_api_role and settings.webhook_delivery_enabled:
        from preloop.services.event_webhooks.worker import (
            get_webhook_delivery_worker,
        )

        webhook_delivery_worker = get_webhook_delivery_worker()
        await webhook_delivery_worker.start()
        logger.info("Webhook delivery worker started.")
    else:
        logger.info("Skipping webhook delivery worker for %s role.", service_role)

    # Recover orphaned flow executions (skip in testing mode)
    recovery_service = None
    if not is_testing and is_api_role:
        from preloop.services.execution_recovery import get_recovery_service
        from preloop.services.flow_execution_dispatcher import (
            flow_execution_worker_enabled,
        )

        # When flow orchestration runs on sync workers, API must not start
        # in-process orchestrators (unsafe with multiple API replicas).
        # Workers re-dispatch stale claims on boot instead.
        skip_recovery = (
            os.getenv("SKIP_EXECUTION_RECOVERY", "false").lower() == "true"
            or flow_execution_worker_enabled()
        )
        if flow_execution_worker_enabled():
            logger.info(
                "Skipping API execution recovery "
                "(FLOW_EXECUTION_WORKER_ENABLED=true; workers own orchestration)"
            )
        elif skip_recovery:
            logger.warning("Skipping execution recovery (SKIP_EXECUTION_RECOVERY=true)")
        else:
            recovery_service = get_recovery_service()
            logger.info("Checking for orphaned flow executions to recover...")
            try:
                # Get a database session for recovery
                db = next(get_db_session())
                try:
                    recovered_count = (
                        await recovery_service.recover_orphaned_executions(db)
                    )
                    if recovered_count > 0:
                        logger.info(
                            f"Recovered {recovered_count} orphaned execution(s)"
                        )
                    else:
                        logger.info("No orphaned executions found")
                finally:
                    db.close()
            except Exception as e:
                logger.error(
                    f"Error recovering orphaned executions: {type(e).__name__}"
                )
                # Don't fail startup - continue anyway
    else:
        logger.info("Skipping execution recovery for %s role.", service_role)

    # Start MCP server lifespan (skip in testing mode)
    mcp_lifespan = None
    if not is_testing and is_api_role:
        from preloop.services.mcp_http import get_mcp_lifespan_manager

        mcp_lifespan = get_mcp_lifespan_manager()
        if mcp_lifespan:
            await mcp_lifespan.__aenter__()
            logger.info("MCP server lifespan started")
        else:
            logger.warning("No MCP lifespan manager available")
    else:
        logger.info("Skipping MCP server for %s role.", service_role)

    # Audit collection belongs to core in API, gateway and chat processes.
    # Start before extensions; legacy audit plugins do not own this lifecycle.
    from preloop.services.audit import start_audit, stop_audit

    start_audit()

    # Initialize plugin system (skip in testing mode)
    plugin_manager = None
    if not is_testing and is_api_role:
        from preloop.plugins import get_plugin_manager

        logger.info("Initializing plugin system...")
        plugin_manager = get_plugin_manager()
        await plugin_manager.startup_all()
        logger.info(
            f"Plugin system initialized. "
            f"Registered {len(plugin_manager.list_condition_evaluators())} condition evaluators."
        )
    elif not is_testing and is_gateway_role:
        from preloop.plugins import get_plugin_manager

        plugin_manager = get_plugin_manager()
        # Required policy initialization must fail startup if unavailable.
        # API plugin startup starts unrelated schedulers and is not safe here.
        await plugin_manager.startup_gateway()
    else:
        logger.info("Skipping plugin system for %s role.", service_role)

    # Plan catalog diagnostic (skip in testing mode). A deploy that ships a
    # new plan without running the catalog sync script leaves the database
    # projection unmapped, and the only symptom is a failed checkout. Log it
    # once at boot, naming the plan and the command. Database reads only, no
    # provider calls, and never a reason to fail startup. No-ops without the
    # Enterprise billing plugin.
    if not is_testing and is_api_role and plugin_manager is not None:
        try:
            check = plugin_manager.get_service("billing_catalog_check")
            if check is not None:
                db = next(get_db_session())
                try:
                    check(db)
                finally:
                    db.close()
        except Exception as e:
            logger.warning(f"Plan catalog check did not run: {type(e).__name__}")

    # Register instance and send version check (skip in testing mode)
    if not is_testing and is_api_role:
        from preloop.services.instance_service import register_instance

        try:
            await register_instance()
        except Exception as e:
            logger.warning(f"Instance registration failed: {type(e).__name__}")
            # Don't fail startup - continue anyway
    else:
        logger.info("Skipping instance registration for %s role.", service_role)

    # Repair legacy default approval workflows (skip in testing mode).
    # Older builds created the per-account default workflow with
    # ``approval_type="manual"`` and could leave it without any approver.
    # Both make the workflow unusable: the dialog renders the type as blank,
    # and approval requests routed through it have no one able to act on
    # them. The repair pass is idempotent and safe to run on every boot.
    if not is_testing and is_api_role:
        try:
            from preloop.services.approval_workflow_service import (
                run_default_approval_workflow_startup_repair,
            )

            from preloop.models.crud.agent_note_policy import seed_all_note_policies
            from preloop.models.db.session import get_session_factory

            stats = run_default_approval_workflow_startup_repair()
            with get_session_factory()() as note_policy_db:
                seed_all_note_policies(note_policy_db)
            if stats["broken"] or stats["missing"]:
                logger.info(
                    "Default approval workflow repair pass complete: "
                    "scanned=%(broken)s, repaired=%(repaired)s, "
                    "missing=%(missing)s, seeded=%(seeded)s" % stats
                )
        except Exception as e:
            logger.warning(
                f"Default approval workflow repair pass failed: {type(e).__name__}"
            )
    else:
        logger.info("Skipping approval workflow repair pass for %s role.", service_role)

    # Encrypt any legacy plaintext tracker credentials at rest (idempotent).
    # Per-row failures are handled inside the backfill; catch only import/DB
    # setup failures here so unexpected bugs still fail startup loudly.
    if not is_testing and is_api_role:
        try:
            from sqlalchemy.exc import SQLAlchemyError

            from preloop.services.tracker_credential_backfill import (
                run_tracker_credential_encryption_backfill,
            )

            tracker_stats = run_tracker_credential_encryption_backfill()
            if (
                tracker_stats["migrated_api_keys"]
                or tracker_stats["migrated_webhook_secrets"]
            ):
                logger.info(
                    "Tracker credential backfill complete: "
                    "scanned=%(scanned)s, api_keys=%(migrated_api_keys)s, "
                    "webhook_secrets=%(migrated_webhook_secrets)s" % tracker_stats
                )
        except (ImportError, SQLAlchemyError) as e:
            logger.warning(f"Tracker credential backfill failed: {type(e).__name__}")

    # All roles, including a dedicated gateway, need the same current prices.
    from preloop.services.model_content_policy import set_model_io_approval_loop
    from preloop.services.model_price_catalog import start_price_map_refresh
    from preloop.services.reviewed_model_price_refresh import (
        start_reviewed_price_refresh,
    )

    price_refresher = start_reviewed_price_refresh()
    # Merge the upstream price map on startup and every TTL so a model the
    # vendored snapshot lacks is priced without waiting for a miss (#801).
    price_map_refresher = start_price_map_refresh()
    identity_worker = None
    codex_login_worker = None
    if not is_testing and is_api_role:
        from preloop.services.provider_identity import run_identity_backfill

        identity_worker = asyncio.create_task(run_identity_backfill())
        from preloop.services.codex_login_renewal import run_codex_login_renewal

        codex_login_worker = asyncio.create_task(run_codex_login_renewal())
    set_model_io_approval_loop(asyncio.get_running_loop())
    if not is_testing:
        # Tests start many applications in one process; none is the last.
        exempt_startup_objects_from_gc()
    try:
        yield
    finally:
        if identity_worker is not None:
            identity_worker.cancel()
            await asyncio.gather(identity_worker, return_exceptions=True)
        if codex_login_worker is not None:
            codex_login_worker.cancel()
            await asyncio.gather(codex_login_worker, return_exceptions=True)
        if owner_consent_notifications is not None:
            owner_consent_notifications.cancel()
            await asyncio.gather(owner_consent_notifications, return_exceptions=True)
        set_model_io_approval_loop(None)
        if price_refresher is not None:
            await price_refresher.stop()
        if price_map_refresher is not None:
            await price_map_refresher.stop()

    # Shutdown logic

    # Wait for in-flight flow executions to complete (skip in testing mode)
    if not is_testing and recovery_service:
        logger.info("Waiting for in-flight flow executions to complete...")
        try:
            # Wait up to 5 minutes for recovery tasks to complete
            await recovery_service.wait_for_completion(timeout=300)
            logger.info("All in-flight executions completed or timed out.")
        except Exception as e:
            logger.error(
                f"Error waiting for executions to complete: {type(e).__name__}"
            )
    else:
        logger.info("Skipping execution wait for %s role.", service_role)

    # Stop version checker (skip in testing mode)
    if not is_testing and is_api_role:
        from preloop.services.instance_service import stop_version_checker

        stop_version_checker()

    # Shutdown plugin system (skip in testing mode)
    if not is_testing and plugin_manager:
        logger.info("Shutting down plugin system...")
        try:
            if is_api_role:
                await plugin_manager.shutdown_all()
            else:
                await plugin_manager.shutdown_gateway()
            logger.info("Plugin system shut down successfully.")
        except Exception as e:
            logger.error(f"Error shutting down plugins: {type(e).__name__}")
    else:
        logger.info("Skipping plugin shutdown for %s role.", service_role)

    # Stop MCP server lifespan (skip in testing mode)
    if not is_testing and mcp_lifespan:
        try:
            await mcp_lifespan.__aexit__(None, None, None)
            logger.info("MCP server lifespan stopped")
        except Exception as e:
            logger.error(f"Error stopping MCP lifespan: {type(e).__name__}")
    else:
        logger.info("Skipping MCP shutdown for %s role.", service_role)

    if notification_worker:
        notification_worker.cancel()
        await asyncio.gather(notification_worker, return_exceptions=True)
    if budget_delivery:
        budget_delivery.cancel()
        await asyncio.gather(budget_delivery, return_exceptions=True)

    # Stop the webhook delivery worker. In-flight deliveries are lost from
    # this process, not from the queue: their claim lease lapses and the next
    # process picks them up, so at-least-once still holds across a restart.
    if webhook_delivery_worker:
        try:
            await webhook_delivery_worker.stop()
            logger.info("Webhook delivery worker stopped.")
        except Exception as e:
            logger.error(f"Error stopping webhook delivery worker: {type(e).__name__}")

    # Stop the audit chain sealer. Rows it did not reach stay unsealed and are
    # picked up by the next process; the chain is append only, so an
    # interrupted pass costs nothing but lag.
    if not is_testing and audit_chain_sealer:
        try:
            await audit_chain_sealer.stop()
            logger.info("Audit chain sealer stopped.")
        except Exception as e:
            logger.error(f"Error stopping audit chain sealer: {type(e).__name__}")

    # Stop the session search backfill sweeper. A pass in flight finishes the
    # source it is chunking and stops; the watermark it already persisted is
    # where the next process resumes, so an interrupted pass costs nothing.
    if not is_testing and session_search_backfill_sweeper:
        try:
            await session_search_backfill_sweeper.stop()
            logger.info("Session search backfill sweeper stopped.")
        except Exception as e:
            logger.error(
                f"Error stopping session search backfill sweeper: {type(e).__name__}"
            )

    if not is_testing and discovery_candidate_purge_sweeper:
        try:
            await discovery_candidate_purge_sweeper.stop()
        except Exception as e:
            logger.error(
                f"Error stopping discovery candidate purge: {type(e).__name__}"
            )

    if not is_testing and mcp_sign_in_expiry_sweeper:
        try:
            await mcp_sign_in_expiry_sweeper.stop()
        except Exception as e:
            logger.error(f"Error stopping MCP sign-in expiry: {type(e).__name__}")

    if readiness_sweeper:
        await readiness_sweeper.stop()

    if anthropic_cache_input_repair:
        try:
            await anthropic_cache_input_repair.stop()
        except Exception:
            logger.error("Error stopping Anthropic cache input repair")

    if not is_testing and runner_session_sweeper:
        try:
            await runner_session_sweeper.stop()
        except Exception:
            logger.error("Error stopping runner session sweeper")

    if not is_testing and issue_cost_rebuild_sweeper:
        try:
            await issue_cost_rebuild_sweeper.stop()
            logger.info("Issue cost rebuild sweeper stopped.")
        except Exception as e:
            logger.error(
                f"Error stopping issue cost rebuild sweeper: {type(e).__name__}"
            )

    # Stop the retention purge sweeper. A pass in flight finishes its current
    # batch and stops at the next check; batches are small on purpose so this
    # is a short wait, and a half-done purge is simply resumed next pass.
    if not is_testing and retention_purge_sweeper:
        try:
            await retention_purge_sweeper.stop()
            logger.info("Retention purge sweeper stopped.")
        except Exception as e:
            logger.error(f"Error stopping retention purge sweeper: {type(e).__name__}")

    # Stop the optimization-job sweeper and abandon in-flight optimization
    # jobs (skip in testing mode). shutdown(wait=False) on purpose: a model
    # pass can take minutes; abandoned rows are failed by the sweeper after
    # restart with the retriable user-facing copy.
    if not is_testing and optimization_job_sweeper:
        from preloop.services.session_optimization_jobs import shutdown_job_executor

        try:
            await optimization_job_sweeper.stop()
            logger.info("Optimization job sweeper stopped.")
        except Exception as e:
            logger.error(f"Error stopping optimization job sweeper: {type(e).__name__}")
        shutdown_job_executor()
        logger.info("Optimization job executor shut down.")
    else:
        logger.info("Skipping optimization job shutdown for %s role.", service_role)

    # Stop the execution monitor (skip in testing mode)
    if not is_testing and execution_monitor:
        try:
            await execution_monitor.stop()
            execution_monitor.contribution_check = None
            logger.info("Execution monitor stopped.")
        except Exception as e:
            logger.error(f"Error stopping execution monitor: {type(e).__name__}")
    else:
        logger.info("Skipping execution monitor shutdown for %s role.", service_role)

    # Stop the DB pool monitor
    if db_pool_monitor:
        try:
            await db_pool_monitor.stop()
            logger.info("DB pool monitor stopped.")
        except Exception as e:
            logger.error(f"Error stopping DB pool monitor: {type(e).__name__}")

    # Cancel the NATS consumer task (skip in testing mode)
    if not is_testing and getattr(app.state, "nats_connected", False):
        if hasattr(app.state, "nats_consumer_task"):
            app.state.nats_consumer_task.cancel()
            logger.info("NATS consumer for WebSockets stopped.")

        logger.info("Shutting down NATS connection...")
        try:
            await close_nats()
            logger.info("NATS connection closed.")
        except Exception as e:
            logger.error(f"Error closing NATS connection: {type(e).__name__}")
    else:
        logger.info("Skipping NATS shutdown for %s role.", service_role)

    logger.info("Shutting down application...")
    logger.info("Shutting down API usage recorder...")
    try:
        from preloop.services.otel_export import shutdown_otel

        shutdown_otel()
    except Exception:
        logger.debug("OTLP shutdown failed", exc_info=True)

    stop_audit()
    shutdown_api_usage_recorder()
    shutdown_api_traffic_recorder()
    # Restore the original jsonable_encoder
    import fastapi.encoders

    if hasattr(app.state, "original_jsonable_encoder"):
        fastapi.encoders.jsonable_encoder = app.state.original_jsonable_encoder
        logger.info("Restored original jsonable_encoder.")
    logger.info("Application shutdown complete.")


def _register_gateway_routes(app: FastAPI) -> None:
    """Mount OpenAI/Anthropic/Gemini gateway routers."""
    from preloop.api.endpoints import anthropic_gateway, gemini_gateway, openai_gateway

    app.include_router(
        openai_gateway.router,
        prefix="/openai/v1",
        tags=["OpenAI Gateway"],
        include_in_schema=False,
    )
    app.include_router(
        anthropic_gateway.router,
        prefix="/anthropic/v1",
        tags=["Anthropic Gateway"],
        include_in_schema=False,
    )
    app.include_router(
        gemini_gateway.router,
        prefix="/gemini/v1beta",
        tags=["Gemini Gateway"],
        include_in_schema=False,
    )


def _register_control_plane_routes(
    app: FastAPI, *, plugin_manager: Any, base_dir: Path
) -> None:
    """Import and mount API-only routers, MCP, and auth.

    Kept out of module import so ``PRELOOP_SERVICE_ROLE=gateway`` does not
    pay for flow orchestration, MCP HTTP, or the control-plane surface.
    """
    from preloop.api.auth import auth_router, get_current_active_user
    from preloop.api.endpoints.overview import router as overview_router

    app.include_router(overview_router, prefix="/api/v1", tags=["overview"])
    from preloop.api.endpoints.overview_pulse import router as overview_pulse_router

    app.include_router(overview_pulse_router, prefix="/api/v1", tags=["overview"])
    from preloop.api.endpoints.outcomes import router as outcomes_router

    app.include_router(outcomes_router, prefix="/api/v1", tags=["outcomes"])
    from preloop.api.endpoints import (
        account,
        actions,
        agent_control,
        agent_control_attachments,
        agent_control_queue,
        agent_sessions,
        desktop,
        agent_deployments,
        agent_discovery,
        extension_content,
        extension_risk,
        extension_inventory,
        agent_approval,
        discovery_devices,
        member_visibility,
        agent_permission,
        ai_models,
        fleet_map,
        approval_bypass,
        approval_requests,
        anthropic_usage,
        artifact_search,
        audio,
        audit,
        audit_chain,
        azure_devops_webhooks,
        bitbucket_dc_webhooks,
        budget,
        ci_identities,
        comments,
        subscriptions,
        copilot_usage,
        cost,
    )
    from preloop.api.endpoints import embedding as embedding_router
    from preloop.api.endpoints import (
        compliance_check,
        delivery_reports,
        employee_events,
        event_webhooks,
        exports,
        features,
        flows,
        issue_costs,
        issue_lifecycle,
        issue_compliance,
        issue_dependencies,
        issue_duplicates,
        issues,
        kill_switch,
        mcp_code_executions,
        mcp_code_flows,
        mcp_servers,
        upstream_connections,
        notification_preferences,
        operator_notes,
        organizations,
        policies,
        projects,
        public_approval,
        pull_requests,
        retention,
        runner_flow_grants,
        runner_sessions,
        runners,
        runtime_session_artifacts,
        runtime_session_browser_steps,
        runtime_session_desktop,
    )
    from preloop.api.endpoints import search as search_router
    from preloop.api.endpoints import delivery_report_policy
    from preloop.api.endpoints import delivery_report_subscription
    from preloop.api.endpoints import (
        console_briefing,
        console_inbox,
        console_map,
        console_navigation,
        console_outcomes,
        console_plan,
        console_preferences,
        console_price_gaps,
    )
    from preloop.api.endpoints import guide as guide_router
    from preloop.api.endpoints import (
        security_maintenance,
        security_screen,
        session_embedding_settings,
        session_optimization,
        session_saved_searches,
        session_search,
        session_summary_settings,
        spend_outliers,
        tools,
        trackers,
        usage_import,
        webhooks,
        work_cases,
        websockets,
    )

    # OAuth consent page (login form for CLI and MCP OAuth flows)
    from preloop.api.endpoints.oauth_consent import router as oauth_consent_router
    from preloop.services.mcp_http import setup_mcp_routes

    app.include_router(oauth_consent_router)
    logger.info("OAuth consent routes registered")

    # OAuth server endpoints (authorize, token, register, well-known metadata)
    from preloop.api.endpoints.oauth_server import router as oauth_server_router

    app.include_router(oauth_server_router)
    logger.info("OAuth server routes registered")

    # Setup MCP routes with DynamicMCPServer (MUST be before SPA mount)
    setup_mcp_routes(app)
    logger.info("MCP routes configured with DynamicMCPServer")

    # Both editions serve the instance default, including when the optional
    # download analytics plugin also registers historical installer redirects.
    from preloop.api.endpoints import installers

    app.include_router(installers.router)

    # Register plugin routes
    # This allows plugins (both builtin and proprietary) to add their own endpoints
    # We do this before adding standard routers to ensure plugins can override if needed
    # or just be registered alongside
    plugin_manager.register_routes(app)

    # Core API routers
    app.include_router(auth_router, prefix="/api/v1/auth", tags=["Auth"])
    # WebAuthn passkey ceremonies. Mounted WITHOUT an auth dependency:
    # the authentication ceremony must run before the user has a token.
    # Endpoints that need a signed-in user declare it themselves.
    from preloop.api.auth.webauthn_router import router as webauthn_router
    from preloop.api.auth.mfa_router import router as mfa_router

    app.include_router(mfa_router, prefix="/api/v1/auth/mfa", tags=["Auth", "MFA"])

    app.include_router(
        webauthn_router,
        prefix="/api/v1/auth/webauthn",
        tags=["Auth", "Passkeys"],
    )
    from preloop.api.endpoints import agent_enrollment

    app.include_router(
        agent_enrollment.router, prefix="/api/v1", tags=["Agent enrollment"]
    )
    from preloop.api.endpoints import (
        discovery_progress,
        discovery_rules,
        extension_policy,
        managed_bundle,
    )

    app.include_router(discovery_progress.router, prefix="/api/v1")
    app.include_router(discovery_rules.router, prefix="/api/v1")

    app.include_router(managed_bundle.router, prefix="/api/v1")
    app.include_router(extension_policy.router, prefix="/api/v1")
    app.include_router(extension_policy.runner_router, prefix="/api/v1")
    from preloop.api.endpoints import account_health

    app.include_router(account_health.router, prefix="/api/v1")
    # Before account.router: its "/agents/{agent_id}" routes would otherwise
    # capture "/agents/discovery-candidates".
    app.include_router(
        agent_discovery.router,
        prefix="/api/v1",
        tags=["Agent discovery"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        extension_inventory.router,
        prefix="/api/v1",
        tags=["Agent discovery"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        agent_approval.router,
        prefix="/api/v1",
        tags=["Agent discovery"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        discovery_devices.router,
        prefix="/api/v1",
        tags=["Agent discovery"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        member_visibility.router,
        prefix="/api/v1",
        tags=["Account"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        extension_content.router,
        prefix="/api/v1",
        tags=["Agent discovery"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        extension_risk.router,
        prefix="/api/v1",
        tags=["Agent discovery"],
        dependencies=[Depends(get_current_active_user)],
    )
    # Runner tokens authenticate on their own routes without user credentials.
    app.include_router(
        agent_discovery.runner_router, prefix="/api/v1", tags=["Runner discovery"]
    )
    app.include_router(
        extension_content.runner_router, prefix="/api/v1", tags=["Runner discovery"]
    )
    # OTLP/HTTP receiver (#1412). Authenticates its own telemetry:ingest key
    # (Bearer or x-api-key), so no user dependency here.
    from preloop.api.endpoints import telemetry_otlp

    app.include_router(
        telemetry_otlp.router, prefix="/api/v1", tags=["Telemetry ingest"]
    )
    from preloop.api.endpoints import gateway_identity_providers

    app.include_router(
        gateway_identity_providers.router,
        prefix="/api/v1",
        tags=["Gateway Identity Providers"],
    )
    from preloop.api.endpoints import claude_org_connections

    app.include_router(
        claude_org_connections.router,
        prefix="/api/v1",
        tags=["Claude Organization Connections"],
    )
    from preloop.api.endpoints import claude_org_device_bootstrap, claude_org_devices

    app.include_router(claude_org_devices.router, prefix="/api/v1")
    app.include_router(claude_org_device_bootstrap.router, prefix="/api/v1")
    # Before account.router: its "/runtime-sessions/{runtime_session_id}"
    # route would otherwise capture "/runtime-sessions/resolve". Gateway
    # bearer auth happens inside the route (#1358).
    from preloop.api.endpoints import runtime_session_resolve

    app.include_router(
        runtime_session_resolve.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
    )
    # Human items ("Needs you") for the CLI's local MCP bridge. Before
    # account.router: its "GET /agents/{agent_id}" route would otherwise
    # capture "GET /agents/items" and authenticate the agent's credential as
    # a user session, refusing durable managed-agent keys.
    from preloop.api.endpoints import agent_items

    app.include_router(agent_items.router, prefix="/api/v1")
    app.include_router(
        account.router,
        prefix="/api/v1",
        tags=["Account"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        account.public_router,
        prefix="/api/v1",
        tags=["Account"],
    )  # Public account endpoints (no auth required)
    app.include_router(
        public_approval.router, tags=["Public Approval"], include_in_schema=False
    )  # No auth required, mounted at /approval (not /api/v1/approval)
    app.include_router(
        features.router,
        prefix="/api/v1",
        tags=["Features"],
        include_in_schema=False,
    )  # No auth required
    app.include_router(
        trackers.router,
        prefix="/api/v1",
        tags=["Trackers"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        bitbucket_dc_webhooks.router,
        prefix="/api/v1",
        tags=["Trackers"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        azure_devops_webhooks.router,
        prefix="/api/v1",
        tags=["Trackers"],
        dependencies=[Depends(get_current_active_user)],
    )
    from preloop.api.endpoints import (
        connected_mcp_clients,
        access_requests,
        server_requests,
        effective_access,
        tool_outcomes,
        tool_exec,
        tool_sets,
    )

    app.include_router(tool_exec.router, prefix="/api/v1")

    app.include_router(tool_sets.router, prefix="/api/v1")
    app.include_router(access_requests.router, prefix="/api/v1")
    app.include_router(server_requests.router, prefix="/api/v1")
    app.include_router(effective_access.router, prefix="/api/v1")
    app.include_router(tool_outcomes.router, prefix="/api/v1")

    from preloop.api.endpoints import flow_governor

    app.include_router(flow_governor.router, prefix="/api/v1")

    app.include_router(connected_mcp_clients.router, prefix="/api/v1")
    app.include_router(mcp_code_executions.router, prefix="/api/v1")
    app.include_router(mcp_code_flows.router, prefix="/api/v1")
    app.include_router(
        mcp_servers.router,
        prefix="/api/v1",
        tags=["MCP Servers"],
        dependencies=[Depends(get_current_active_user)],
    )
    from preloop.api.endpoints import rest_api_services

    app.include_router(
        rest_api_services.router,
        prefix="/api/v1",
        tags=["MCP Servers"],
        dependencies=[Depends(get_current_active_user)],
    )
    # Public MCP OAuth callback (no auth — user is redirected by external server)
    app.include_router(mcp_servers.oauth_callback_router)
    app.include_router(upstream_connections.router, prefix="/api/v1")
    app.include_router(
        tools.router,
        prefix="/api/v1",
        tags=["Tools"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        approval_requests.router,
        prefix="/api/v1",
        tags=["Approval Requests"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        approval_bypass.router,
        prefix="/api/v1",
        tags=["Approval Bypasses"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        agent_deployments.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        kill_switch.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        exports.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        ci_identities.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        subscriptions.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    # Every webhook handler declares its own actor dependency: the five
    # principal-owned subscription operations use get_current_actor so a
    # restricted CI credential classified by the ASGI guard can reach them,
    # and the human-only operations keep get_current_active_user. A router
    # level human dependency would run first and reject the machine token
    # with 401 (see tests/api/test_ci_subscription_app_wiring.py).
    app.include_router(event_webhooks.router, prefix="/api/v1")
    app.include_router(fleet_map.router, prefix="/api/v1")
    app.include_router(
        retention.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        audit.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        audit_chain.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        audit_chain.signing_router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        notification_preferences.router,
        prefix="/api/v1/notification-preferences",
        tags=["Notification Preferences"],
        # No router-level auth - individual endpoints handle their own auth
        # /register-device and /register-via-token are public (token-based)
    )
    for console_router in (
        console_briefing.router,
        console_preferences.router,
        console_navigation.router,
        console_map.router,
        console_inbox.router,
        console_outcomes.router,
        console_plan.router,
        console_price_gaps.router,
    ):
        app.include_router(
            console_router,
            prefix="/api/v1/console",
            tags=["Console"],
            dependencies=[Depends(get_current_active_user)],
        )
    # Each user's own onboarding intent and Next steps dismissals.
    app.include_router(
        guide_router.router,
        prefix="/api/v1/guide",
        tags=["Guide"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(actions.router, prefix="/api/v1", tags=["Actions"])
    # Note: Issue dependencies endpoint is now loaded via plugins/analytics
    app.include_router(
        organizations.router,
        prefix="/api/v1",
        tags=["Organizations"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        projects.router,
        prefix="/api/v1",
        tags=["Projects"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        pull_requests.router,
        prefix="/api/v1",
        tags=["Projects"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        issues.router,
        prefix="/api/v1",
        tags=["Issues"],
        dependencies=[Depends(get_current_active_user)],
    )
    # Reviewing stored evidence and verifying edits do not require model access.
    for work_router in (
        issue_dependencies.work_router,
        issue_compliance.work_router,
        issue_duplicates.work_router,
    ):
        app.include_router(
            work_router,
            prefix="/api/v1",
            tags=["Issues"],
            dependencies=[Depends(get_current_active_user)],
        )
    app.include_router(
        issue_lifecycle.router,
        prefix="/api/v1",
        tags=["Issues"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        security_maintenance.router,
        prefix="/api/v1",
        tags=["Security Maintenance"],
        dependencies=[Depends(get_current_active_user)],
    )
    # Note: Issue compliance endpoint is now loaded via plugins/analytics
    app.include_router(
        comments.router,
        prefix="/api/v1",
        tags=["Comments"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        search_router.router,
        prefix="/api/v1",
        tags=["Search"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        embedding_router.router,
        prefix="/api/v1",
        tags=["Embeddings"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        ai_models.router,
        prefix="/api/v1",
        tags=["AI Models"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        audio.router,
        prefix="/api/v1",
        tags=["Audio"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        budget.router,
        prefix="/api/v1",
        tags=["Budget"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        spend_outliers.router,
        prefix="/api/v1",
        tags=["Attention"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        cost.router,
        prefix="/api/v1",
        tags=["Cost Analytics"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(compliance_check.router, prefix="/api/v1")
    app.include_router(
        delivery_reports.router,
        prefix="/api/v1",
        tags=["Delivery Reports"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        issue_costs.router,
        prefix="/api/v1",
        tags=["Cost Analytics"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        anthropic_usage.router,
        prefix="/api/v1",
        tags=["Cost Analytics"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        copilot_usage.router,
        prefix="/api/v1",
        tags=["Cost Analytics"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        usage_import.router,
        prefix="/api/v1",
        tags=["Usage Import"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        session_optimization.router,
        prefix="/api/v1",
        tags=["Session Optimization"],
        dependencies=[Depends(get_current_active_user)],
    )
    # Note: Issue duplicates endpoint is now loaded via plugins/analytics
    app.include_router(webhooks.router, prefix="/api/v1", tags=["Webhooks"])
    app.include_router(employee_events.router, prefix="/api/v1")
    from preloop.api.endpoints import flow_artifacts, publication_credentials

    app.include_router(flow_artifacts.router, prefix="/api/v1", tags=["Flow artifacts"])
    from preloop.api.endpoints import (
        action_plans,
        agent_panel,
        contribution,
        contribution_status,
        agent_settings,
        flow_conversations,
    )

    # Before agent_settings: its /conversations/{id}/{section} would shadow events.
    app.include_router(action_plans.router, prefix="/api/v1")
    app.include_router(agent_panel.router, prefix="/api/v1")
    app.include_router(contribution.router, prefix="/api/v1")
    app.include_router(contribution_status.router, prefix="/api/v1")
    app.include_router(agent_settings.router, prefix="/api/v1")

    app.include_router(
        flow_conversations.router, prefix="/api/v1", tags=["Flow conversations"]
    )
    app.include_router(publication_credentials.router, prefix="/api/v1")
    from preloop.api.endpoints import flow_reviews, flow_state, result_validation

    app.include_router(flow_reviews.router, prefix="/api/v1", tags=["Flows"])

    app.include_router(flow_state.router, prefix="/api/v1", tags=["Flows"])
    from preloop.api.endpoints import ci_health as ci_health_endpoints

    app.include_router(ci_health_endpoints.router, prefix="/api/v1", tags=["Flows"])

    app.include_router(result_validation.router, prefix="/api/v1")
    app.include_router(
        flows.router,
        prefix="/api/v1",
        tags=["Flows"],
        # dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        runners.router,
        prefix="/api/v1",
        tags=["Runners"],
    )
    app.include_router(
        runner_flow_grants.router,
        prefix="/api/v1",
        tags=["Runners"],
    )
    app.include_router(
        runner_sessions.router,
        prefix="/api/v1",
        tags=["Runner sessions"],
    )
    # #1482 persists sessions and talks to the runner for these routes.
    from preloop.services.runner_session_api_service import (
        RunnerRemoteSessionService,
    )

    runner_sessions.register_runner_session_service(RunnerRemoteSessionService())

    # Policies router for policy-as-code YAML import/export
    app.include_router(
        policies.router,
        prefix="/api/v1",
        tags=["Policies"],
        dependencies=[Depends(get_current_active_user)],
    )
    from preloop.api.endpoints import policy_classifiers, policy_proposals

    app.include_router(policy_proposals.router, prefix="/api/v1", tags=["Policies"])

    app.include_router(
        policy_classifiers.router,
        prefix="/api/v1",
        tags=["Policies"],
        dependencies=[Depends(get_current_active_user)],
    )
    from preloop.api.endpoints import tool_registry

    app.include_router(
        tool_registry.router,
        prefix="/api/v1",
        tags=["Policies"],
        dependencies=[Depends(get_current_active_user)],
    )
    from preloop.api.endpoints import policy_notices

    app.include_router(
        policy_notices.router,
        prefix="/api/v1",
        tags=["Policies"],
        dependencies=[Depends(get_current_active_user)],
    )

    # Security-screen scoring endpoint (QM external proxy contract).
    # Auth is handled in-endpoint: callers send an API key in x-api-key.
    app.include_router(
        security_screen.router,
        prefix="/api/v1",
        tags=["Security Screen"],
    )

    # WebSocket router
    app.include_router(websockets.router, prefix="/api/v1", tags=["WebSockets"])
    app.include_router(
        agent_control.router,
        prefix="/api/v1",
        tags=["Agent Control"],
    )
    # Upload and grant routes authenticate the user per route; the plugin's
    # attachment download authenticates with its runtime bearer instead.
    app.include_router(
        agent_control_attachments.router,
        prefix="/api/v1",
        tags=["Agent Control"],
    )
    app.include_router(
        agent_control_queue.router,
        prefix="/api/v1",
        tags=["Agent Control"],
    )
    app.include_router(
        agent_sessions.router,
        prefix="/api/v1",
        tags=["Agent Control"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        desktop.router,
        prefix="/api/v1",
        tags=["Desktop Views"],
    )
    app.include_router(
        agent_permission.router,
        prefix="/api/v1",
        tags=["Agent Permissions"],
    )
    from preloop.api.endpoints import session_supervision

    app.include_router(session_supervision.router, prefix="/api/v1")
    from preloop.api.endpoints import chat

    app.include_router(chat.router, prefix="/api/v1")
    from preloop.api.endpoints.chat_setup import router as chat_setup_router

    app.include_router(chat_setup_router, prefix="/api/v1")

    # Operator notes: authored on the console/CLI half (session auth), and
    # pulled on the harness half (runtime bearer, authenticated in-route).
    app.include_router(
        operator_notes.router,
        prefix="/api/v1",
        tags=["Operator Notes"],
    )
    # Ranked search over session content. POST only, so the query text stays
    # out of access logs; see the module docstring.
    app.include_router(
        session_search.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
        dependencies=[Depends(get_current_active_user)],
    )
    # Browser steps authenticate with the agent bearer inside the route.
    # A console-user dependency would reject the runtime key this exists for.
    app.include_router(
        runtime_session_browser_steps.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
    )
    # Same agent-bearer authentication as browser steps (#1568).
    app.include_router(
        runtime_session_desktop.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
    )
    # Artifact deposit and list authenticate inside the route for the same
    # reason: the agent's runtime key is the main caller.
    app.include_router(
        runtime_session_artifacts.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
    )
    app.include_router(
        artifact_search.router,
        prefix="/api/v1",
        tags=["Artifacts"],
    )
    # Saved searches for that endpoint. They sit under the search path, not
    # beside it, because a two segment sibling of /runtime-sessions would be
    # matched as a session id by the account router first.
    app.include_router(
        session_saved_searches.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
        dependencies=[Depends(get_current_active_user)],
    )
    # One read per approval or run case for the console.
    app.include_router(
        work_cases.router,
        prefix="/api/v1",
        dependencies=[Depends(get_current_active_user)],
    )

    # Delivery Report policy (#2020): account layer and per-repository
    # overrides. Saving the account layer is a budget decision.
    app.include_router(
        delivery_report_policy.router,
        prefix="/api/v1",
        tags=["Delivery Report"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        delivery_report_subscription.router,
        prefix="/api/v1",
        tags=["Delivery Report"],
        dependencies=[Depends(get_current_active_user)],
    )
    # The opt-out link in every report email: the signed token is the
    # credential, so it is mounted without authentication.
    app.include_router(
        delivery_report_subscription.public_router,
        prefix="/api/v1",
        tags=["Delivery Report"],
        include_in_schema=False,
    )

    # Per account opt in for embedding session content, including how much of
    # a session is embedded. Read is a sessions permission, write is a budget
    # one; see the module docstring.
    app.include_router(
        session_embedding_settings.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
        dependencies=[Depends(get_current_active_user)],
    )
    app.include_router(
        session_summary_settings.router,
        prefix="/api/v1",
        tags=["Runtime Sessions"],
        dependencies=[Depends(get_current_active_user)],
    )

    from preloop.api.endpoints import invitations, teams, users

    app.include_router(users.router, prefix="/api/v1", tags=["Users"])
    app.include_router(teams.router, prefix="/api/v1", tags=["Teams"])
    app.include_router(invitations.router, prefix="/api/v1", tags=["Invitations"])
    app.include_router(
        invitations.public_router, prefix="/api/v1", tags=["Invitations"]
    )

    # --- Public Approval Page ---
    @app.get("/approval/{request_id}", include_in_schema=False, response_model=None)
    async def serve_approval_page(
        request: Request, request_id: str
    ) -> FileResponse | RedirectResponse:
        """Serve the tokenized public page, or send bare links to console.

        Email/Slack links include ``?token=`` and must keep working
        without a login. MCP and in-session notices are token-free and
        used to hit this path; without a token the HTML page always
        404s on ``/data``. Redirect those to the authed SPA route.
        """
        token = (request.query_params.get("token") or "").strip()
        if not token:
            try:
                approval_id = str(UUID(request_id))
            except ValueError:
                raise HTTPException(status_code=404, detail="Not found") from None
            return RedirectResponse(
                url=f"/console/approval/{quote(approval_id, safe='')}",
                status_code=302,
            )
        approval_html_path = base_dir / "preloop" / "templates" / "approval.html"
        return FileResponse(str(approval_html_path), media_type="text/html")

    # --- Public Invitation Accept Page ---
    @app.get("/invitations/accept", include_in_schema=False)
    async def serve_invitation_accept_page() -> FileResponse:
        """Serve the public invitation accept page."""
        invitation_html_path = (
            base_dir / "preloop" / "templates" / "invitation-accept.html"
        )
        return FileResponse(str(invitation_html_path), media_type="text/html")


class PreloopAPI(FastAPI):
    """Keep REST diagnostics outside error handling and all user middleware."""

    def build_middleware_stack(self) -> ASGIApp:
        return ServerVersionMiddleware(super().build_middleware_stack())


def create_app(*, contributions: "Adapters | None" = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        contributions: Optional installation capabilities for the human console.

    Returns:
        FastAPI: The configured FastAPI application.
    """
    from preloop.services.auth_revocation import install_revocation_notifications

    install_revocation_notifications()

    # Load environment variables from .env file
    # load_dotenv()

    # Define base directory relative to this file's location
    base_dir = Path(__file__).resolve().parent.parent.parent

    # Initialize FastAPI app
    app = PreloopAPI(
        title="Preloop API",
        description="REST API for Preloop issue tracking management",
        version=__version__,
        openapi_url="/api/v1/openapi.json",  # Keep OpenAPI schema URL
        docs_url=None,  # Disable the automatic docs at /docs
        redoc_url=None,  # Disable the automatic redoc at /redoc
        lifespan=lifespan,
    )

    if contributions is not None:
        app.state.contribution_adapters = contributions

    # EE #66: 429 body with the stable ``rate_limited`` code and Retry-After.
    from preloop.services.rate_limit import install_rate_limit_handler

    install_rate_limit_handler(app)

    @app.exception_handler(RequestValidationError)
    async def request_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Return validation diagnostics without serializing or logging inputs."""
        path = getattr(request.scope.get("route"), "path", request.url.path)
        # A lazily included router exposes its template without the API prefix.
        resource = path.removeprefix("/api/v1/").lstrip("/")
        section = resource.partition("/")[0]
        carries_credentials = resource.startswith(
            "account/agents/with-access"
        ) or section in {
            "ai-models",
            "auth",
            "effective-access",
            "invitations",
            "mcp-servers",
            "oauth",
            "trackers",
        }
        detail = [
            {
                # The last segment for an unknown field is a submitted key.
                "loc": (
                    error["loc"][:-1]
                    if carries_credentials and error["type"] == "extra_forbidden"
                    else error["loc"]
                ),
                "type": error["type"],
                "msg": (
                    "Invalid value for this request type"
                    if error["type"] == "union_tag_invalid"
                    else error["msg"]
                ),
            }
            for error in exc.errors()
        ]
        content: dict[str, Any] = {"detail": detail}
        if any(error["type"] == "approval_route_conflict" for error in detail):
            content["error_code"] = "approval_route_conflict"
        elif section in {"approval-workflows", "approval-routes"}:
            content["error_code"] = "approval_route_invalid"
        return JSONResponse(status_code=422, content=content)

    from preloop.models.crud.permission import LastOwnerError

    @app.exception_handler(LastOwnerError)
    async def last_owner_exception_handler(
        request: Request, exc: LastOwnerError
    ) -> JSONResponse:
        """Refuse a change that would leave an account without an owner."""
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    # Add global exception handler to ensure all errors are logged
    @app.exception_handler(ModelGatewayAPIError)
    async def model_gateway_exception_handler(
        request: Request, exc: ModelGatewayAPIError
    ) -> JSONResponse:
        """Render provider-native gateway error bodies."""
        logger.warning("Model gateway error: error_type=%s", type(exc).__name__)
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_payload(),
            headers=exc.response_headers(),
        )

    @app.exception_handler(SQLAlchemyPoolTimeout)
    async def pool_timeout_exception_handler(
        request: Request | WebSocket, exc: SQLAlchemyPoolTimeout
    ) -> JSONResponse | None:
        """Turn a connection-pool timeout into a fast, honest 503.

        A saturated pool is a capacity problem, not a server bug. Reporting it
        as 503 with ``Retry-After`` lets clients and load balancers back off,
        and keeps it out of the 500 rate that pages someone.
        """
        logger.warning("Database pool exhausted: error_type=%s", type(exc).__name__)
        if isinstance(request, WebSocket):
            if request.application_state != WebSocketState.DISCONNECTED:
                await request.close(
                    code=1013, reason="Database overloaded; retry shortly"
                )
            return None
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "Server database connection pool is exhausted. "
                    "Please retry shortly."
                )
            },
            headers={"Retry-After": "1"},
        )

    @app.exception_handler(SQLAlchemyIntegrityError)
    async def integrity_error_handler(
        request: Request | WebSocket, exc: SQLAlchemyIntegrityError
    ) -> JSONResponse | None:
        """Name the violated constraint, and answer a blocked delete with 409.

        Only catalog names are logged and returned (SQLSTATE, constraint and
        table), never the statement or the row values.
        """
        diag = integrity_error_diagnostics(exc)
        method = request.scope.get("method", "WEBSOCKET")
        blocked_delete = (
            not isinstance(request, WebSocket)
            and method == "DELETE"
            and diag.sqlstate == FOREIGN_KEY_VIOLATION
        )
        # A blocked delete is an expected client outcome, not a server fault.
        logger.log(
            logging.WARNING if blocked_delete else logging.ERROR,
            "%s IntegrityError in %s %s: status=%s sqlstate=%s constraint=%s table=%s",
            "Blocked delete" if blocked_delete else "Unhandled",
            method,
            _diagnostic_path(request.url.path),
            409 if blocked_delete else 500,
            diag.sqlstate,
            diag.constraint,
            diag.table,
        )
        if isinstance(request, WebSocket):
            if request.application_state != WebSocketState.DISCONNECTED:
                await request.close(code=1011, reason="Internal server error")
            return None
        if blocked_delete:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": (
                        "This cannot be deleted while other records still refer "
                        f"to it ({diag.table or 'unknown table'}). Remove or "
                        "detach those records first."
                    ),
                    "blocked_by": {
                        "table": diag.table,
                        "constraint": diag.constraint,
                    },
                },
            )
        return JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )

    @app.exception_handler(StarletteHTTPException)
    async def safe_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        """Keep SQL and bound values out of errors wrapped by endpoints."""
        cause: BaseException | None = exc
        seen: set[int] = set()
        while cause is not None and id(cause) not in seen:
            if isinstance(cause, SQLAlchemyError):
                if isinstance(exc.detail, str):
                    # A fixed public message stays, including a 500. Redact when
                    # the text still carries the driver, statement, or parameters.
                    private = (
                        getattr(cause, "statement", None),
                        str(getattr(cause, "orig", "") or ""),
                        str(cause),
                        "[SQL:",
                        "[parameters:",
                    )
                    if not any(part and part in exc.detail for part in private):
                        seen.add(id(cause))
                        cause = cause.__cause__ or cause.__context__
                        continue
                return JSONResponse(
                    status_code=exc.status_code,
                    content={
                        "detail": "Internal server error"
                        if exc.status_code >= 500
                        else "Database request failed"
                    },
                    headers=exc.headers,
                )
            seen.add(id(cause))
            cause = cause.__cause__ or cause.__context__
        from preloop.api.route_errors import route_error_code

        code = route_error_code(request.url.path, exc)
        if code:
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "error_code": code},
                headers=exc.headers,
            )
        return await http_exception_handler(request, exc)

    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(Exception)
    async def global_exception_handler(
        request: Request | WebSocket, exc: Exception
    ) -> JSONResponse | None:
        """Log the original exception without eagerly formatting ORM input."""
        logger.error(
            "Unhandled %s in %s %s at %s",
            type(exc).__name__,
            request.scope.get("method", "WEBSOCKET"),
            _diagnostic_path(request.url.path),
            exception_frames(exc),
        )
        if isinstance(request, WebSocket):
            if request.application_state != WebSocketState.DISCONNECTED:
                await request.close(code=1011, reason="Internal server error")
            return None
        # Re-raise HTTPException as-is
        if isinstance(exc, HTTPException):
            return JSONResponse(
                status_code=exc.status_code, content={"detail": exc.detail}
            )
        # Return 500 for all other exceptions
        return JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )

    # Replace the default jsonable_encoder function with our custom one
    def custom_jsonable_encoder(obj: Any, *args: Any, **kwargs: Any) -> Any:
        # First let FastAPI's encoder prepare the object
        encoded = jsonable_encoder(obj, *args, **kwargs)
        # Then manually process any datetime objects that might have been missed
        if isinstance(encoded, dict):
            for key, value in encoded.items():
                if isinstance(value, datetime):
                    encoded[key] = value.isoformat()
        elif isinstance(encoded, list):
            for i, item in enumerate(encoded):
                if isinstance(item, datetime):
                    encoded[i] = item.isoformat()
                elif isinstance(item, dict):
                    for key, value in item.items():
                        if isinstance(value, datetime):
                            item[key] = value.isoformat()
        return encoded

    # Added first, so innermost: refusals still get CORS headers and are counted,
    # and credential classification keeps its own reserved pool.
    if os.getenv("PRELOOP_SERVICE_ROLE", "all").lower() in {"all", "api"}:
        read_limit = read_admission_limit()
        if read_limit is not None:
            app.add_middleware(ReadAdmissionMiddleware, limit=read_limit)

    # Normalize the small tracker response before outer middleware encodes it.
    app.add_middleware(CliCheckinReleaseMiddleware)

    # Configure CORS
    # In development/local mode, allow all origins for MCP and agent containers
    # In production, this should be restricted to specific domains
    dev_mode = os.getenv("DEV_MODE", "false").lower() == "true"
    cors_origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    # Allow all origins in development mode for MCP clients (including containers)
    if dev_mode or os.getenv("ALLOW_ALL_ORIGINS", "false").lower() == "true":
        cors_origins = ["*"]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Browser-side adapters read the session the gateway attributed the
        # request to (#1358). The console retries a refused read.
        expose_headers=[
            "X-Preloop-Runtime-Session-Id",
            "Retry-After",
            REFUSAL_HEADER,
        ],
    )

    service_role = os.getenv("PRELOOP_SERVICE_ROLE", "all").lower()
    is_api_role = service_role in {"all", "api", "chat"}
    is_gateway_role = service_role in {"all", "gateway", "chat"}

    # Add profiling middleware only for core API
    if is_api_role:
        app.add_middleware(PyinstrumentMiddleware)

    # Add WebSocket authentication middleware
    # Validates Bearer token during HTTP upgrade before WebSocket handshake
    if is_api_role:
        from preloop.api.middleware import WebSocketAuthMiddleware

        app.add_middleware(WebSocketAuthMiddleware)

    # Rewrite /mcp → /mcp/v1 before Starlette's Mount can redirect.
    # Must be registered here (not in setup_mcp_routes) to guarantee it's
    # in the middleware stack before the first request.
    if is_api_role:
        from preloop.services.mcp_http import MCPPathRewriteMiddleware

        app.add_middleware(MCPPathRewriteMiddleware)

    # Registered last so all API/gateway roles deny restricted credentials
    # before legacy authentication, routing, body parsing or downstream work.
    from preloop.api.middleware.ci_auth import RestrictedCiAuthMiddleware

    app.add_middleware(RestrictedCiAuthMiddleware)

    # API usage and traffic recording is registered after (outside) the CI
    # middleware so it also sees requests that middleware rejects. It only
    # reads the outcome; authorization still happens before any handler.
    # Can be disabled with DISABLE_API_USAGE_TRACKING=true for debugging
    if (
        is_api_role
        and os.getenv("TESTING") != "true"
        and os.getenv("DISABLE_API_USAGE_TRACKING", "false").lower() != "true"
    ):
        app.add_middleware(ApiUsageMiddleware)

    # HSTS settings are validated here so an invalid HSTS_PRELOAD combination
    # refuses to start the service (#2279). The middleware is registered after
    # plugin middlewares below so it stays outermost.
    from preloop.api.middleware.hsts import HSTSMiddleware, HSTSSettings

    hsts_settings = HSTSSettings.from_env()

    # --- Local API docs assets ---
    # Serve the pinned Swagger UI and ReDoc bundles from the API origin so the
    # documentation pages render on air-gapped installs and under a strict CSP
    # that blocks third-party CDNs. The files live in ``preloop/static/vendor``
    # with their provenance and SHA-256 hashes; see the README next to them.
    app.mount(
        "/static",
        StaticFiles(directory=str(base_dir / "preloop" / "static")),
        name="static",
    )

    # --- Custom API Docs Routes (Moved to /docs/api and /docs/redoc) ---
    # FastAPI caches route callables. Resolve the serving app from the request
    # so those caches cannot retain each application created by tests or reloads.
    @app.get("/docs/api", include_in_schema=False)  # Changed path
    async def custom_swagger_ui_html(request: Request) -> Any:
        return get_swagger_ui_html(
            openapi_url=request.app.openapi_url,
            title=f"{request.app.title} - Swagger UI",
            oauth2_redirect_url=request.app.swagger_ui_oauth2_redirect_url,
            swagger_js_url="/static/vendor/swagger-ui-bundle.js",
            swagger_css_url="/static/vendor/swagger-ui.css",
            # FastAPI's default favicon points at fastapi.tiangolo.com.
            swagger_favicon_url="/static/vendor/favicon.png",
        )

    @app.get("/api/v1/openapi.yaml", include_in_schema=False)
    @app.get("/api/v1/spec", include_in_schema=False)
    async def get_openapi_yaml(request: Request) -> Any:
        import yaml  # type: ignore
        from fastapi.responses import PlainTextResponse

        schema = request.app.openapi()
        yaml_str = yaml.dump(schema, sort_keys=False)
        return PlainTextResponse(yaml_str, media_type="application/x-yaml")

    @app.get("/docs/redoc", include_in_schema=False)  # Changed path
    async def custom_redoc_html(request: Request) -> Any:
        return get_redoc_html(
            openapi_url=request.app.openapi_url,
            title=f"{request.app.title} - ReDoc",
            redoc_js_url="/static/vendor/redoc.standalone.js",
            redoc_favicon_url="/static/vendor/favicon.png",
            # ReDoc injects a fonts.googleapis.com stylesheet by default; the
            # self-hosted bundle renders with system fonts instead.
            # The pinned ReDoc 2.0.0 bundle also hardcodes a sidebar logo at
            # cdn.redoc.ly and hides it on error. get_redoc_html cannot
            # override that URL, and the page still renders without it.
            with_google_fonts=False,
        )

    # Add custom OpenAPI schema
    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema  # type: ignore

        openapi_schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )

        from preloop.route_fields import ROUTE_FIELDS

        # Describe the same alias choices that the request models validate.
        route_titles = {
            "approval_workflow": "Approval route",
            "approval_workflow_id": "Approval route ID",
            "approval_policy_id": "Approval route ID",
        }
        for schema in openapi_schema["components"]["schemas"].values():
            properties = schema.get("properties", {})
            for key, field in list(properties.items()):
                if key in route_titles:
                    field["title"] = route_titles[key]
                if key == "approval_policy_id":
                    field["deprecated"] = True
                if key not in ROUTE_FIELDS or key == "workflows":
                    continue
                new = ROUTE_FIELDS[key]
                properties[new] = {**field, "title": new.replace("_", " ").capitalize()}
                field["deprecated"] = True
                required = schema.get("required", [])
                if key in required:
                    required.remove(key)
                    if not required:
                        del schema["required"]
                    schema.setdefault("allOf", []).append(
                        {"anyOf": [{"required": [new]}, {"required": [key]}]}
                    )

        # Add security schemes and requirements
        openapi_schema["components"]["securitySchemes"] = {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
                "description": "JWT token for authentication",
            },
            "runnerToken": {
                "type": "http",
                "scheme": "bearer",
                "description": "Registered runner token, limited to its own device reporting routes",
            },
        }

        # Apply security to all endpoints except auth endpoints, landing page, health checks, and docs
        excluded_prefixes = [
            "/api/v1/auth",
            "/approval",  # Public approval endpoints (token-based, no login required)
            "/api/v1/billing/plans",
            "/api/v1/mcp-servers/oauth/client.json",
            "/api/v1/billing/create-checkout-session",
            "/api/v1/webhooks/flows",
            "/api/v1/employee-events/",
            "/api/v1/chat/ingress/",
            "/",
            "/static",
            "/register",
            "/logout",
            "/api/v1/health",
            "/api/v1/features",
            "/approval",
        ]
        for path in openapi_schema["paths"]:
            # Check if path starts with any excluded prefix
            is_excluded = False
            for prefix in excluded_prefixes:
                if path == prefix or (prefix != "/" and path.startswith(prefix)):
                    is_excluded = True
                    break
            if not is_excluded:
                # Check if path is exactly /api/v1/openapi.json
                if path == app.openapi_url:
                    continue  # Don't require auth for the schema itself

                for method in openapi_schema["paths"][path]:
                    if method.lower() != "options":  # Skip OPTIONS method
                        runner_reporting = path in {
                            "/api/v1/runners/{runner_id}/discovery-policy",
                            "/api/v1/runners/{runner_id}/discovery-reports",
                            "/api/v1/runners/{runner_id}/extension-content/missing",
                            "/api/v1/runners/{runner_id}/extension-content",
                        }
                        openapi_schema["paths"][path][method]["security"] = [
                            {"runnerToken" if runner_reporting else "bearerAuth": []}
                        ]

        from preloop.api.middleware.ci_auth import CI_ROUTE_POLICIES
        from preloop.schemas.ci_execution import CiReviewRequest, CiStopRequest
        from preloop.schemas.ci_subscription import (
            CiSubscriptionCreate,
            CiSubscriptionUpdate,
        )

        for path, operations in openapi_schema["paths"].items():
            for method, operation in operations.items():
                if method.upper() not in {
                    "GET",
                    "POST",
                    "PUT",
                    "PATCH",
                    "DELETE",
                    "HEAD",
                    "OPTIONS",
                }:
                    continue
                for parameter in operation.get("parameters", []):
                    if parameter["in"] == "query" and parameter["name"] in ROUTE_FIELDS:
                        parameter["deprecated"] = True
                if path.startswith("/api/v1/approval-routes"):
                    operation["tags"] = ["Approval routes"]
                if path.startswith(
                    ("/api/v1/approval-workflows", "/api/v1/approval-routes")
                ):
                    operation["summary"] = operation["summary"].replace(
                        "Approval Workflow", "Approval Route"
                    )
                    response = operation["responses"].get("200", {})
                    content = response.get("content", {}).get("application/json", {})
                    if "title" in content.get("schema", {}):
                        content["schema"]["title"] = operation["summary"] + " Response"
                action = CI_ROUTE_POLICIES.get((method.upper(), path))
                operation["x-restricted-ci"] = action.value if action else "deny"
                if (
                    method.upper() == "POST"
                    and path == "/api/v1/flows/{flow_id}/trigger"
                ):
                    operation["x-restricted-ci-request-schema"] = (
                        CiReviewRequest.model_json_schema()
                    )
                elif (
                    method.upper() == "POST"
                    and path == "/api/v1/flows/executions/{execution_id}/command"
                ):
                    operation["x-restricted-ci-request-schema"] = (
                        CiStopRequest.model_json_schema()
                    )
                if (
                    path == "/api/v1/event-webhooks/endpoints"
                    and method.upper() == "POST"
                ):
                    operation["x-restricted-ci-request-schema"] = (
                        CiSubscriptionCreate.model_json_schema()
                    )
                elif (
                    path == "/api/v1/event-webhooks/endpoints/{endpoint_id}"
                    and method.upper() == "PATCH"
                ):
                    operation["x-restricted-ci-request-schema"] = (
                        CiSubscriptionUpdate.model_json_schema()
                    )
                elif (
                    path
                    == "/api/v1/event-webhooks/endpoints/{endpoint_id}/secret/rotate"
                    and method.upper() == "POST"
                ):
                    operation["x-restricted-ci-request-schema"] = {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    }
                responses = operation.setdefault("responses", {})
                responses.setdefault(
                    "401", {"description": "Invalid or expired credential"}
                )
                responses.setdefault(
                    "403",
                    {
                        "description": "Operation or resource denied for restricted CI credentials"
                    },
                )
                responses.setdefault(
                    "503", {"description": "Credential verification unavailable"}
                )

        app.openapi_schema = openapi_schema  # type: ignore
        return app.openapi_schema  # type: ignore

    app.openapi = custom_openapi  # type: ignore

    # Health/version remain available on every role for container probes.
    from preloop.api.endpoints import health, version

    app.include_router(
        health.router, prefix="/api/v1", tags=["Health"], include_in_schema=False
    )
    app.include_router(
        version.router, prefix="/api/v1", tags=["Version"], include_in_schema=False
    )

    plugin_manager = None
    if is_api_role or is_gateway_role:
        from preloop.plugins import get_plugin_manager

        plugin_manager = get_plugin_manager()
        for plugin in plugin_manager._plugins.values():
            app.dependency_overrides.update(plugin.get_dependencies())
            for middleware in plugin.get_middlewares():
                app.add_middleware(middleware)

    # Last added is outermost in Starlette: every response, including early
    # denials from core or plugin middlewares, gets HSTS on HTTPS requests.
    if is_api_role:
        app.add_middleware(PermissionCheckMiddleware)
    app.add_middleware(HSTSMiddleware, settings=hsts_settings)

    if is_api_role:
        if plugin_manager is None:
            raise RuntimeError("plugin manager required for the api role")
        _register_control_plane_routes(
            app, plugin_manager=plugin_manager, base_dir=base_dir
        )

    if is_gateway_role:
        _register_gateway_routes(app)

    from preloop.api.permission_dependencies import validate_permission_routes

    validate_permission_routes(app)

    # Install the process-wide encoder only after app construction succeeds.
    import fastapi.encoders

    app.state.original_jsonable_encoder = fastapi.encoders.jsonable_encoder
    fastapi.encoders.jsonable_encoder = custom_jsonable_encoder
    from preloop.services.builtin_conversation import instance_enabled

    if instance_enabled() and hasattr(app.state, "dynamic_mcp"):
        from preloop.services.builtin_management import admit
        from preloop.services.management_tools import ManagementBridge

        app.state.dynamic_mcp.management_bridge = ManagementBridge(app, admit)
    return app
