"""HTTP transport setup for DynamicFastMCP with authentication and context injection.

This module sets up FastMCP's StreamableHTTP transport with middleware that injects
authenticated user context for per-request tool filtering.
"""

import inspect
import json
import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Optional
from urllib.parse import urlparse

from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from preloop.api.auth.key_scopes import mcp_scope_allowed
from preloop.api.loop_safety import run_db_off_loop
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    UserContext,
    create_user_context_from_scope,
)
from preloop.services.mcp_http import MCP_ORIGINAL_PATH_KEY, PreloopBearerAuthBackend
from preloop.services.mcp_protocol import (
    MCPProtocolMiddleware,
    configure_mcp_request_limit,
)

logger = logging.getLogger(__name__)

# Context variable to store user context for the current request
_current_user_context: ContextVar[Optional[UserContext]] = ContextVar(
    "mcp_user_context", default=None
)


_code_scope: ContextVar[Scope | None] = ContextVar("mcp_code_scope", default=None)


async def _authenticate_code_caller(scope: Scope) -> UserContext:
    """Authenticate HTTP requests and in-process flow credentials identically."""
    try:
        recheck = scope.get("preloop.code_flow_recheck")
        if recheck is not None:
            await run_db_off_loop(recheck)
        credentials = await PreloopBearerAuthBackend().authenticate(
            HTTPConnection(scope)
        )
        if not credentials:
            raise PermissionError
        refreshed = {**scope, "auth": credentials[0], "user": credentials[1]}
        caller = await run_db_off_loop(
            lambda: create_user_context_from_scope(refreshed)
        )
    except Exception:
        # Authentication and database failures must not expose bearer details
        # to a worker or fall back to the admitted catalogue.
        raise PermissionError from None

    if (
        caller is None
        or not caller.code_mode
        or caller.tool_set_unavailable
        or not mcp_scope_allowed(caller.api_key_scopes, "mcp:read")
        or not mcp_scope_allowed(caller.api_key_scopes, "mcp:write")
    ):
        raise PermissionError
    return caller


@asynccontextmanager
async def code_flow_caller(
    token: str, recheck: Callable[[], None]
) -> AsyncIterator[UserContext]:
    """Bind the execution key and its live authorization check to every child."""
    scope: Scope = {
        "type": "http",
        "headers": [(b"authorization", b"Bearer " + token.encode())],
        "preloop.code_mode": True,
        "preloop.code_flow_recheck": recheck,
    }
    caller = await _authenticate_code_caller(scope)
    context = _current_user_context.set(caller)
    request = _code_scope.set(scope)
    try:
        yield caller
    finally:
        _code_scope.reset(request)
        _current_user_context.reset(context)


@asynccontextmanager
async def fresh_code_caller(original: UserContext) -> AsyncIterator[UserContext]:
    """Reauthenticate each child against the admitted identity and tool set."""
    scope = _code_scope.get()
    if scope is None:
        # Direct, in-process callers supply their own context provider. Never
        # accept this fallback on a request with an authenticated HTTP user.
        if _current_user_context.get() is not None:
            raise PermissionError
        yield original
        return

    if _current_user_context.get() is not original:
        raise PermissionError
    caller = await _authenticate_code_caller(scope)
    pinned = (
        "account_id",
        "user_id",
        "credential_type",
        "api_key_id",
        "managed_agent_id",
        "runtime_principal_type",
        "runtime_principal_id",
        "runtime_session_id",
        "flow_execution_id",
        "flow_id",
        "oauth_client_id",
        "oauth_token_id",
        "requester_session_digest",
        "tool_set_slug",
        "tool_surface",
    )
    if any(getattr(caller, key) != getattr(original, key) for key in pinned):
        raise PermissionError

    token = _current_user_context.set(caller)
    try:
        yield caller
    finally:
        _current_user_context.reset(token)


class UserContextMiddleware:
    """Middleware that extracts user context and stores it in a context variable.

    This middleware runs for each request and extracts the authenticated user's
    context, storing it in a context variable that the DynamicFastMCP server
    can access during tool listing and execution.

    Returns 401 Unauthorized when no valid auth token is provided, which
    triggers OAuth discovery in MCP clients (e.g. Claude Desktop).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        logger.info(f"UserContextMiddleware: Processing request to {scope.get('path')}")

        # Extract user context from authenticated scope
        # Several queries on every request: never on the event loop.
        user_context = await run_db_off_loop(
            lambda: create_user_context_from_scope(scope)
        )

        if user_context:
            logger.info(
                f"Setting user context for {user_context.username}, "
                f"has_tracker={user_context.has_tracker}"
            )
        else:
            logger.warning("No user context available, returning 401")
            # Return 401 to trigger OAuth discovery in MCP clients
            base_url = os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
            path = scope.get(MCP_ORIGINAL_PATH_KEY, scope["path"])
            resource_path = "/mcp/v1" if path in {"/v1", "/mcp/v1"} else "/mcp"
            resource_metadata_url = (
                f"{base_url}/.well-known/oauth-protected-resource{resource_path}"
            )
            response = Response(
                content=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "error": {
                            "code": -32001,
                            "message": "Authentication required. Provide Authorization: Bearer <token> header.",
                        },
                    }
                ),
                status_code=401,
                media_type="application/json",
                headers={
                    "WWW-Authenticate": (
                        f'Bearer resource_metadata="{resource_metadata_url}"'
                    ),
                },
            )
            await response(scope, receive, send)
            return

        # Store in context variable for this request's async context
        token = _current_user_context.set(user_context)
        scope_token = _code_scope.set(
            scope if scope.get("preloop.code_mode") is True else None
        )
        try:
            await self.app(scope, receive, send)
        finally:
            _code_scope.reset(scope_token)
            _current_user_context.reset(token)


def mcp_http_allowed_hosts(preloop_url: str | None = None) -> list[str]:
    """Return Host header patterns trusted by FastMCP's request guard.

    FastMCP 3.4+ enables host/origin protection by default and only allows
    loopback hosts plus the ASGI server host. External requests proxied through
    nginx with ``Host: $host`` must be explicitly allowlisted.

    Args:
        preloop_url: Public Preloop base URL. Defaults to ``PRELOOP_URL`` env.

    Returns:
        Host patterns passed to ``http_app(allowed_hosts=...)``.
    """
    url = (
        preloop_url if preloop_url is not None else os.getenv("PRELOOP_URL", "")
    ).strip()
    if not url:
        return []

    hostname = urlparse(url).hostname
    if not hostname:
        return []

    hosts = [hostname]
    if hostname.endswith(".test.preloop.ai"):
        hosts.append("*.test.preloop.ai")
    return hosts


def mcp_http_allowed_origins(preloop_url: str | None = None) -> list[str]:
    """Return browser Origin values trusted by FastMCP's request guard."""
    url = (
        preloop_url if preloop_url is not None else os.getenv("PRELOOP_URL", "")
    ).strip()
    if not url:
        return []
    return [url.rstrip("/")]


def get_current_user_context() -> Optional[UserContext]:
    """Get the current user context from the context variable.

    This function is registered with DynamicFastMCP as the user context provider.
    It retrieves the user context that was set by UserContextMiddleware.

    Returns:
        UserContext if available, None otherwise
    """
    context = _current_user_context.get()
    if context:
        logger.debug(f"Retrieved user context for {context.username}")
    return context


def setup_dynamic_mcp_http(mcp: DynamicFastMCP):
    """Set up StreamableHTTP transport for DynamicFastMCP with authentication.

    This wraps FastMCP's built-in streamable_http_app with:
    1. Authentication middleware (validates Bearer tokens)
    2. User context middleware (extracts and stores user context)

    Args:
        mcp: DynamicFastMCP instance to set up

    Returns:
        ASGI app ready to handle MCP StreamableHTTP requests
    """
    # Register the user context provider with the MCP server
    mcp.set_user_context_provider(get_current_user_context)
    logger.info("Registered user context provider with DynamicFastMCP")

    # Get FastMCP's built-in HTTP app with StreamableHTTP transport
    # path="/v1" means it will serve on /v1 within the mounted app
    # So mounting at /mcp makes it available at /mcp/v1
    # NOTE: json_response must be None (not True) to allow SSE streaming for progress
    # NOTE: stateless_http=True prevents session state issues on server restart
    http_app_kwargs: dict[str, object] = {
        "path": "/v1",
        "transport": "streamable-http",
        "json_response": None,  # Allow SSE streaming for progress notifications
        "stateless_http": True,  # Don't maintain session state (allows clean reconnections)
        "host_origin_protection": True,
    }
    http_app_params = inspect.signature(mcp.http_app).parameters
    allowed_hosts = mcp_http_allowed_hosts()
    if "allowed_hosts" in http_app_params and allowed_hosts:
        http_app_kwargs["allowed_hosts"] = allowed_hosts
    allowed_origins = mcp_http_allowed_origins()
    if "allowed_origins" in http_app_params and allowed_origins:
        http_app_kwargs["allowed_origins"] = allowed_origins

    base_app = mcp.http_app(**http_app_kwargs)
    configure_mcp_request_limit(base_app)
    logger.info(
        "Got FastMCP's http_app with streamable-http transport for path /v1 "
        f"(allowed_hosts={allowed_hosts or 'default'})"
    )

    # Wrap with our middleware layers
    # Layer 1: User context middleware (extracts and stores user context)
    context_app = UserContextMiddleware(MCPProtocolMiddleware(base_app))

    # Layer 2: Authentication middleware (validates Bearer tokens)
    auth_app = AuthenticationMiddleware(
        context_app,
        backend=PreloopBearerAuthBackend(),
    )

    logger.info("DynamicFastMCP HTTP transport configured with authentication")
    return auth_app
