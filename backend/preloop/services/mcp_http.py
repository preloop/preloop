"""MCP HTTP Streaming integration for DynamicMCPServer.

This module provides FastAPI integration for the DynamicMCPServer using
StreamableHTTP transport with JWT authentication.
"""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from functools import partial
from typing import Any, Optional

from fastapi import Depends, FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, Response
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from sqlalchemy.orm import Session
from starlette.authentication import AuthCredentials, AuthenticationBackend
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from preloop.models.crud.member_display import member_name
from preloop.models.crud.managed_agent_auth import ManagedAgentPrincipal
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.auth.jwt import get_user_from_token_if_valid
from preloop.api.auth.key_scopes import is_single_purpose_api_key
from preloop.models import models
from preloop.services.mcp_client_usage import (
    record_agent_connection,
    record_client_use,
)
from preloop.services.dynamic_mcp_server import (
    DynamicMCPServer,
    has_tracker,
    initialize_dynamic_mcp_server,
)
from preloop.models.db.session import get_db_session as get_db

logger = logging.getLogger(__name__)

MCP_ORIGINAL_PATH_KEY = "preloop.mcp_original_path"

# Global server instance
_mcp_server_instance: Optional[DynamicMCPServer] = None

# The DynamicFastMCP that serves /mcp in this process (set by setup_mcp_routes).
# Endpoints that must drop its cached proxied-tool wrappers look it up here.
_dynamic_fastmcp_instance: Optional[Any] = None


class MCPPathRewriteMiddleware:
    """ASGI middleware: rewrite /mcp → /mcp/v1.

    Starlette's Mount("/mcp", ...) returns a 301 redirect for the exact
    path /mcp (to /mcp/).  MCP clients using StreamableHTTP POST cannot
    follow redirects, so we transparently rewrite the path before the
    router ever sees it.

    Must be added in app.py alongside other middleware to ensure correct
    timing (before the middleware stack is built).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        # Never silently downgrade a Code Mode connection to native tools.
        code_path = re.fullmatch(
            r"/mcp(?:/v1)?(?:/sets/[a-z0-9]+(?:-[a-z0-9]+)*)?"
            r"(/discovery)?/code(/discovery)?/?",
            path,
        )
        if scope["type"] == "http" and code_path:
            from preloop.services.mcp_code_gateway import available

            if not any(code_path.groups()) and await asyncio.to_thread(available):
                rewritten = dict(scope)
                rewritten["preloop.code_mode"] = True
                rewritten[MCP_ORIGINAL_PATH_KEY] = path
                rewritten["path"] = "/mcp/v1"
                rewritten["raw_path"] = b"/mcp/v1"
                if "/sets/" in path:
                    rewritten["preloop.tool_set_slug"] = path.split("/sets/")[1].split(
                        "/"
                    )[0]
                await self.app(rewritten, receive, send)
                return
            await JSONResponse(
                {"error": "code_mode_unavailable"},
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return
        selected = re.fullmatch(
            r"/mcp(?:/v1)?(?:/sets/([a-z0-9]+(?:-[a-z0-9]+)*))?(/discovery)?/?",
            path,
        )
        if (
            scope["type"] == "http"
            and selected
            and (path == "/mcp" or selected[1] or selected[2])
        ):
            scope = dict(scope)
            if selected[2]:
                scope["preloop.discovery_mode"] = True
            if selected[1]:
                scope["preloop.tool_set_slug"] = selected[1]
            scope[MCP_ORIGINAL_PATH_KEY] = scope["path"]
            scope["path"] = "/mcp/v1"
            scope["raw_path"] = b"/mcp/v1"
        await self.app(scope, receive, send)


class _MCPRootPathHandler:
    """Wraps the MCP ASGI app to handle / by rewriting to /v1.

    After Starlette's Mount strips the /mcp prefix, requests to /mcp/
    arrive as path=/. The MCP app only serves /v1, so this wrapper
    transparently rewrites / (and empty path) to /v1.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") in ("", "/"):
            scope = dict(scope)
            scope["path"] = "/v1"
            scope["raw_path"] = b"/v1"
        await self.app(scope, receive, send)


class PreloopBearerAuthBackend(AuthenticationBackend):
    """
    Authentication backend that validates Bearer tokens using Preloop's existing auth.

    This integrates our API key and JWT authentication with the MCP authentication system.
    """

    async def authenticate(self, conn: HTTPConnection):
        """Extract and validate Bearer token from Authorization header."""
        # Extract Authorization header (case-insensitive)
        auth_header = next(
            (
                conn.headers.get(key)
                for key in conn.headers
                if key.lower() == "authorization"
            ),
            None,
        )

        if not auth_header or not auth_header.lower().startswith("bearer "):
            # Log at INFO to help diagnose MCP clients that don't send headers
            req_path = (
                getattr(conn, "scope", {}).get("path", "?")
                if hasattr(conn, "scope")
                else "?"
            )
            logger.info(
                f"MCP auth: no Bearer token in Authorization header "
                f"(path={req_path}, "
                f"headers_present={[k for k in conn.headers.keys()]})"
            )
            return None

        token = auth_header[7:]  # Remove "Bearer " prefix

        # Get database session
        db = next(get_db())
        try:
            # Validate the token using our existing auth system (API keys / JWTs)
            current_user = await get_user_from_token_if_valid(
                token,
                db,
                allow_managed_agent=True,
                allow_tool_set_key=True,
                allow_restricted_runtime=getattr(conn, "scope", {}).get("type")
                == "http",
            )
            # The key and OAuth lookups are queries too, on every request.
            result, record_use = await run_db_off_loop(
                lambda: self._resolve_principal(db, token, current_user), session=db
            )
        finally:
            # Closing the auth transaction can issue a deferred API key update.
            await run_db_off_loop(db.close, releasing_connection=True)

        if record_use is not None:
            await asyncio.to_thread(record_use)
        return result

    def _resolve_principal(
        self,
        db: Session,
        token: str,
        current_user: models.User | ManagedAgentPrincipal | None,
    ) -> tuple[
        tuple[AuthCredentials, AuthenticatedUser] | None, Callable[[], object] | None
    ]:
        """Resolve what the token stands for, in a worker.

        Args:
            db: The request's authentication session.
            token: The bearer token.
            current_user: Who the token authenticated as, if anybody.

        Returns:
            The authentication result, None when refused, and how to record the
            use once the authentication session has closed.
        """
        if current_user:
            # Try to load the API key if this is an API key token (for flow context)
            api_key_obj = None
            if token and "." not in token:  # API keys don't have dots (JWTs do)
                from preloop.models.crud import crud_api_key

                api_key_obj = getattr(
                    current_user, "_auth_api_key", None
                ) or crud_api_key.get_by_key(db, key=token)

            built = self._build_auth_result(token, current_user, api_key_obj)
            context = getattr(api_key_obj, "context_data", None)
            if built is None or not (
                api_key_obj is not None
                and isinstance(current_user, ManagedAgentPrincipal)
                and isinstance(context, dict)
                and "agent_access" in context
            ):
                return built, None
            # This session closes without a commit; record the use on its
            # own, after closing, so the add-agent check shows Connected.
            return built, partial(
                record_agent_connection,
                str(api_key_obj.account_id),
                str(api_key_obj.id),
            )

        if "." not in token:
            from preloop.models.crud import crud_api_key

            # Inspect markers only. A refused machine key cannot fall
            # through to another credential namespace or owner identity.
            refused_key = crud_api_key.get_by_key(
                db, key=token, include_restricted=True
            )
            if (
                refused_key is not None
                and refused_key.requires_machine_authorization is True
            ):
                return None, None

        # Fallback: check OAuth MCP opaque access tokens
        result = self._check_oauth_token(db, token)
        if result is None:
            return None, None
        access = result[1].access_token
        return result, partial(
            record_client_use,
            str(access.user.account_id),
            str(access.user.id),
            access.oauth_client_id,
        )

    def _check_oauth_token(
        self, db: Session, token: str
    ) -> tuple[AuthCredentials, AuthenticatedUser] | None:
        """Check the OAuth MCP access token table for an opaque token."""
        import time

        from preloop.api.auth.identity import require_session_membership
        from preloop.models.crud.oauth_mcp_client import crud_oauth_mcp_client
        from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
        from preloop.services.authentication_policy import authorize_session_record

        db_token = crud_oauth_mcp_access_token.get_by_token(db, token=token)
        if not db_token:
            return None

        if db_token.is_revoked:
            logger.warning("OAuth MCP access token is revoked")
            return None

        if db_token.expires_at and db_token.expires_at < int(time.time()):
            logger.warning("OAuth MCP access token is expired")
            return None

        # Apply the same human-session gates as the OAuth provider before
        # caching a principal for downstream MCP context construction.
        try:
            user = require_session_membership(db, str(db_token.user_id))
            authorize_session_record(db, user, db_token, purpose="access")
        except HTTPException:
            return None

        client = crud_oauth_mcp_client.get_by_client_id(
            db, client_id=db_token.client_id
        )
        client_name = " ".join((client.client_name or "").split()) if client else ""
        user_name = member_name(user)
        if len(user_name) > 140 and "@" in user_name:
            # Keep the distinguishing address when the name is long.
            user_name = user_name.rsplit(" (", 1)[-1].removesuffix(")")
        label = f"{(client_name or 'MCP client')[:100]}, signed in as {user_name[:140]}"
        result = self._build_auth_result(token, user, oauth_caller_name=label)
        if result is not None:
            object.__setattr__(
                result[1].access_token, "oauth_client_id", db_token.client_id
            )
            object.__setattr__(result[1].access_token, "oauth_token_id", db_token.id)
        return result

    @staticmethod
    def _build_auth_result(
        token: str,
        current_user: models.User | ManagedAgentPrincipal,
        api_key_obj: models.ApiKey | None = None,
        *,
        oauth_caller_name: str | None = None,
    ) -> tuple[AuthCredentials, AuthenticatedUser] | None:
        """Build the Starlette auth result tuple from a validated user.

        A device-scoped key (scopes exactly ``report_discovery``) is refused
        here. This backend never calls ``enforce_api_key_route_scope``, so
        without this check the key would receive the account's MCP tools.
        """
        key = api_key_obj or getattr(current_user, "_auth_api_key", None)
        if is_single_purpose_api_key(key):
            logger.info(
                "Denied device-scoped API key %s on /mcp",
                getattr(key, "id", None),
            )
            return None

        # Create MCP AccessToken with user info stored for later retrieval
        # Store account ID in the AccessToken so we can retrieve the user later
        access_token = AccessToken(
            token=token,
            client_id=str(
                current_user.principal_id
                if isinstance(current_user, ManagedAgentPrincipal)
                else current_user.id
            ),
            scopes=[scope for scope in (key.scopes or []) if isinstance(scope, str)]
            if key
            else [],
            expires_at=None,  # API keys don't expire by default
        )

        # Store user info and API key in AccessToken for later use (avoiding re-validation)
        # Use object.__setattr__() to bypass Pydantic's validation
        object.__setattr__(access_token, "user", current_user)
        if oauth_caller_name:
            object.__setattr__(access_token, "oauth_caller_name", oauth_caller_name)
        if key:
            object.__setattr__(access_token, "api_key", key)
        else:
            from preloop.api.auth.approval_credentials import session_digest

            digest = vars(current_user).get("_auth_session_digest") or session_digest(
                token, None
            )
            object.__setattr__(access_token, "session_digest", digest)

        # Return authentication credentials and user
        # This will be stored in scope["auth"] and scope["user"]
        return (
            AuthCredentials(scopes=access_token.scopes),
            AuthenticatedUser(
                access_token
            ),  # Pass access_token as positional arg (auth_info)
        )


def get_mcp_server() -> DynamicMCPServer:
    """Get or create the MCP server instance.

    Returns:
        DynamicMCPServer instance
    """
    global _mcp_server_instance
    if _mcp_server_instance is None:
        _mcp_server_instance = initialize_dynamic_mcp_server()
        logger.info("MCP server initialized")
    return _mcp_server_instance


async def get_user_context_for_mcp(
    request: Request, db: Session = Depends(get_db)
) -> dict:
    """Extract user context from authenticated request for MCP.

    This function is called by the MCP endpoint after the AuthenticationMiddleware
    has already extracted and validated the Bearer token.

    Args:
        request: FastAPI request (with scope["user"] set by middleware)
        db: Database session

    Returns:
        Dict with user context to inject into MCP request

    Raises:
        HTTPException: If authentication fails
    """
    # Get authenticated user from request scope (set by AuthenticationMiddleware)
    auth_user = request.scope.get("user")

    if not isinstance(auth_user, AuthenticatedUser):
        logger.warning(
            "MCP authentication failed: No authenticated user in request scope"
        )
        raise HTTPException(
            status_code=401,
            detail="Not authenticated. Provide Authorization: Bearer <token> header",
        )

    key = getattr(auth_user.access_token, "api_key", None)
    if (
        key
        and (getattr(key, "context_data", None) or {}).get("read_only_review") is True
    ):
        raise HTTPException(
            status_code=403, detail="Read-only review has no MCP authority"
        )

    # Extract token and cached account from AuthenticatedUser
    token = auth_user.access_token.token
    current_user = getattr(auth_user.access_token, "user", None)

    if not current_user:
        # Fallback: re-validate if account wasn't cached (shouldn't happen)
        logger.warning("Account not cached in access token; revalidating")
        current_user = await get_user_from_token_if_valid(
            token, db, allow_managed_agent=True
        )
        if not current_user:
            logger.warning("MCP authentication failed: could not load user")
            raise HTTPException(status_code=401, detail="Invalid authentication token")

    logger.info("MCP request: user_id=%s", current_user.id)

    # Check if user has tracker(s)
    from preloop.models.crud import crud_account

    def check_tracker() -> bool:
        account = crud_account.get(db, id=current_user.account_id)
        return has_tracker(account, db) if account is not None else False

    user_has_tracker = await run_db_off_loop(check_tracker, session=db)

    # For Phase 1A: Return all default tools if user has tracker
    # Phase 1B will implement granular tool configuration from database
    enabled_default_tools = []
    if user_has_tracker:
        # Empty list means "all default tools" in Phase 1A
        enabled_default_tools = []

    enabled_proxied_tools = []

    user_context = {
        "user_id": str(current_user.id) if current_user.id is not None else None,
        "account_id": str(current_user.account_id),
        "username": current_user.username,
        "has_tracker": user_has_tracker,
        "enabled_default_tools": enabled_default_tools,
        "enabled_proxied_tools": enabled_proxied_tools,
    }

    logger.info(
        f"User context loaded for {current_user.username}: "
        f"has_tracker={user_has_tracker}"
    )

    return user_context


async def mcp_http_streaming_endpoint(
    request: Request, user_context: dict = Depends(get_user_context_for_mcp)
) -> Response:
    """MCP HTTP streaming endpoint with authentication.

    This endpoint handles MCP protocol requests over HTTP streaming.
    It integrates with the DynamicMCPServer and injects user context
    into each request for per-user tool filtering.

    All requests require authentication via Bearer token.

    Args:
        request: FastAPI request
        user_context: User context from authentication

    Returns:
        HTTP streaming response with MCP protocol data
    """
    server = get_mcp_server()

    # Read request body
    try:
        body = await request.json()
    except Exception as e:
        logger.error(f"Failed to parse request body: {type(e).__name__}")
        raise HTTPException(status_code=400, detail="Invalid JSON in request body")

    # Extract MCP method
    method = body.get("method")

    # Handle initialize method
    if method == "initialize":
        logger.info(f"Handling initialize request for user {user_context['username']}")
        response_data = {
            "jsonrpc": "2.0",
            "id": body.get("id", 1),
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {
                    "tools": {},
                },
                "serverInfo": {
                    "name": "preloop-mcp",
                    "version": "1.0.0",
                },
            },
        }
        return Response(
            content=json.dumps(response_data),
            media_type="application/json",
        )

    # Handle notifications/initialized
    if method == "notifications/initialized":
        logger.info(
            f"Handling notifications/initialized for user {user_context['username']}"
        )
        # MCP notifications are fire-and-forget, return 204 No Content
        return Response(status_code=204)

    if method == "tools/list":
        # Get tools for user
        # We need to inject user_context into server.request_context
        # This is a simplified implementation for Phase 1A
        # Full implementation will use StreamableHTTPSessionManager

        logger.info(f"Handling tools/list request for user {user_context['username']}")

        try:
            # Get tools with user context
            from preloop.services.dynamic_mcp_server import UserContext

            user_ctx = UserContext(
                user_id=user_context["user_id"],
                account_id=user_context["account_id"],
                username=user_context["username"],
                has_tracker=user_context["has_tracker"],
                enabled_default_tools=user_context["enabled_default_tools"],
                enabled_proxied_tools=user_context["enabled_proxied_tools"],
            )

            tools = server._get_tools_for_user(user_ctx)

            # Convert tools to MCP format
            tools_list = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                }
                for tool in tools
            ]

            response_data = {
                "jsonrpc": "2.0",
                "id": body.get("id", 1),
                "result": {"tools": tools_list},
            }

            logger.info(
                f"Returning {len(tools_list)} tools for user {user_context['username']}"
            )

            return Response(
                content=json.dumps(response_data),
                media_type="application/json",
            )

        except Exception as e:
            logger.error(f"Error handling tools/list: {type(e).__name__}")
            raise HTTPException(
                status_code=500, detail=f"Internal server error: {str(e)}"
            )

    elif method == "tools/call":
        # Handle tool call
        logger.info(f"Handling tools/call request for user {user_context['username']}")

        tool_name = body.get("params", {}).get("name")
        tool_args = body.get("params", {}).get("arguments", {})

        if not tool_name:
            raise HTTPException(status_code=400, detail="Missing tool name in request")

        try:
            # Get user context object
            from preloop.services.dynamic_mcp_server import UserContext

            user_ctx = UserContext(
                user_id=user_context["user_id"],
                account_id=user_context["account_id"],
                username=user_context["username"],
                has_tracker=user_context["has_tracker"],
                enabled_default_tools=user_context["enabled_default_tools"],
                enabled_proxied_tools=user_context["enabled_proxied_tools"],
            )

            # Check access
            available_tools = server._get_tools_for_user(user_ctx)
            if not any(tool.name == tool_name for tool in available_tools):
                logger.warning(
                    f"User {user_context['username']} attempted to call "
                    f"unauthorized tool: {tool_name}"
                )
                response_data = {
                    "jsonrpc": "2.0",
                    "id": body.get("id", 1),
                    "error": {
                        "code": -32000,
                        "message": f"Access denied: Tool '{tool_name}' is not available",
                    },
                }
                return Response(
                    content=json.dumps(response_data),
                    media_type="application/json",
                )

            # Check if tool requires approval
            approval_required = await server._check_approval_required(
                user_ctx, tool_name
            )

            if approval_required:
                logger.info(
                    f"Tool {tool_name} requires approval - initiating approval flow"
                )
                try:
                    # Wait for approval
                    await server._request_and_wait_for_approval(
                        user_ctx, tool_name, tool_args
                    )
                    logger.info(
                        f"Tool {tool_name} approved - proceeding with execution"
                    )
                except TimeoutError as e:
                    logger.warning(
                        f"Approval timeout for tool {tool_name}: {type(e).__name__}"
                    )
                    response_data = {
                        "jsonrpc": "2.0",
                        "id": body.get("id", 1),
                        "error": {
                            "code": -32000,
                            "message": "Approval timed out",
                        },
                    }
                    return Response(
                        content=json.dumps(response_data),
                        media_type="application/json",
                    )
                except PermissionError as e:
                    logger.warning(
                        f"Approval declined for tool {tool_name}: {type(e).__name__}"
                    )
                    response_data = {
                        "jsonrpc": "2.0",
                        "id": body.get("id", 1),
                        "error": {
                            "code": -32000,
                            "message": "Approval declined",
                        },
                    }
                    return Response(
                        content=json.dumps(response_data),
                        media_type="application/json",
                    )
                except Exception as e:
                    logger.error(
                        f"Approval flow error for tool {tool_name}: {type(e).__name__}"
                    )
                    response_data = {
                        "jsonrpc": "2.0",
                        "id": body.get("id", 1),
                        "error": {
                            "code": -32000,
                            "message": "Approval request failed",
                        },
                    }
                    return Response(
                        content=json.dumps(response_data),
                        media_type="application/json",
                    )

            # Execute tool
            handler = server._tool_handlers.get(tool_name)
            if not handler:
                logger.error(f"No handler found for tool: {tool_name}")
                response_data = {
                    "jsonrpc": "2.0",
                    "id": body.get("id", 1),
                    "error": {
                        "code": -32000,
                        "message": f"Handler not found for tool '{tool_name}'",
                    },
                }
                return Response(
                    content=json.dumps(response_data),
                    media_type="application/json",
                )

            logger.info("Executing tool %s arg_keys=%s", tool_name, sorted(tool_args))

            # Call handler
            result = await handler(**tool_args)

            # Convert result to MCP format
            result_text = (
                result.model_dump_json()
                if hasattr(result, "model_dump_json")
                else str(result)
            )

            response_data = {
                "jsonrpc": "2.0",
                "id": body.get("id", 1),
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": result_text,
                        }
                    ]
                },
            }

            return Response(
                content=json.dumps(response_data),
                media_type="application/json",
            )

        except Exception as e:
            logger.error(f"Error executing tool {tool_name}: {type(e).__name__}")
            response_data = {
                "jsonrpc": "2.0",
                "id": body.get("id", 1),
                "error": {
                    "code": -32000,
                    "message": "Tool execution failed",
                },
            }
            return Response(
                content=json.dumps(response_data),
                media_type="application/json",
            )

    else:
        raise HTTPException(status_code=400, detail=f"Unsupported method: {method}")


# Global MCP lifespan manager (retained for health checks / startup)
_mcp_lifespan_manager = None


def setup_mcp_routes(app: FastAPI):
    """Set up MCP routes in the FastAPI application with StreamableHTTP transport.

    This uses DynamicFastMCP (FastMCP extension) with StreamableHTTP transport
    and per-user tool filtering.

    Args:
        app: FastAPI application instance
    """
    global _mcp_lifespan_manager, _dynamic_fastmcp_instance

    from preloop.services.initialize_mcp import initialize_mcp_with_tools
    from preloop.services.dynamic_fastmcp_http import setup_dynamic_mcp_http

    # Initialize DynamicFastMCP with all tools registered
    mcp = initialize_mcp_with_tools()
    _dynamic_fastmcp_instance = mcp
    app.state.dynamic_mcp = mcp
    logger.info("DynamicFastMCP initialized with tools")

    # Set up StreamableHTTP transport with authentication
    mcp_app = setup_dynamic_mcp_http(mcp)
    logger.info("StreamableHTTP transport configured")

    # The mcp_app returned by setup_dynamic_mcp_http is wrapped with middleware
    # We need to access the underlying Starlette app's lifespan
    # The base app is stored as context_app.app -> base_app
    # Let's unwrap to find the StarletteWithLifespan
    base_app = mcp_app
    while hasattr(base_app, "app"):
        base_app = base_app.app
        if hasattr(base_app, "lifespan"):
            _mcp_lifespan_manager = base_app.lifespan(base_app)
            logger.info("MCP lifespan manager stored")
            break
    else:
        logger.warning("Could not find MCP app with lifespan")

    # Wrap the MCP app so it also handles / → /v1.
    # After Mount strips /mcp, requests to /mcp/ arrive as path=/.
    # Without this wrapper the MCP app (which only serves /v1) returns 404.
    wrapped_mcp_app = _MCPRootPathHandler(mcp_app)

    # Mount at /mcp — the MCP endpoint is at /mcp/v1,
    # and /mcp/ also works thanks to the wrapper above.
    # For exact /mcp (no slash), MCPPathRewriteMiddleware in app.py
    # rewrites to /mcp/v1 before the router sees it.
    app.mount("/mcp", wrapped_mcp_app)

    logger.info("MCP StreamableHTTP transport mounted at /mcp")


def get_mcp_lifespan_manager():
    """Get the MCP lifespan manager for integration with FastAPI lifespan.

    Returns:
        Async context manager for MCP lifespan, or None if not available
    """
    return _mcp_lifespan_manager
