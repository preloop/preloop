"""MCP Client Pool for managing connections to external MCP servers.

This module provides connection pooling and management for external MCP servers.
It pools connection metadata and opens an authenticated session per operation.
"""

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING, cast, Any, AsyncIterator, Dict, List, Optional
from uuid import UUID

import anyio
import httpx as legacy_httpx
import httpx2 as httpx
from mcp import MCPError, types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError

from preloop.services.event_webhooks.targets import INTERNAL_ADDRESS_MESSAGE
from preloop.services.event_webhooks.transport import OutboundBlockedError
from preloop.services.mcp_httpx_client import (
    MCPResponsePolicy,
    create_streamable_mcp_http_client,
)
from preloop.services.upstream_identity import (
    instance_header_enabled,
    instance_id,
    upstream_mcp_identity_headers,
)

if TYPE_CHECKING:
    from preloop.services.runner_mcp import RunnerTarget

logger = logging.getLogger(__name__)

# MCP content blocks forwarded to the agent as-is (#1151).
_PASSTHROUGH_CONTENT_TYPES = (
    types.TextContent,
    types.ImageContent,
    types.AudioContent,
    types.ResourceLink,
    types.EmbeddedResource,
)


def _unwrap_exception_group(exc: BaseException) -> BaseException:
    """Return the first meaningful leaf from a (possibly nested) exception group.

    The MCP streamable-HTTP client runs inside AnyIO task groups, so an upstream
    failure (connection error, HTTP 502, ``McpError: Session terminated``) surfaces
    wrapped in one or more ``ExceptionGroup``/``BaseExceptionGroup`` layers. This
    descends those layers and returns the first ``Exception`` leaf (preferred), or
    the first leaf of any kind, so callers can surface an actionable cause instead
    of the opaque "unhandled errors in a TaskGroup" wrapper.
    """
    if type(exc).__name__ in ("ExceptionGroup", "BaseExceptionGroup"):
        subs = list(getattr(exc, "exceptions", []) or [])
        # Prefer a normal Exception leaf over BaseExceptions (GeneratorExit, etc.).
        for sub in subs:
            leaf = _unwrap_exception_group(sub)
            if isinstance(leaf, Exception):
                return leaf
        for sub in subs:
            leaf = _unwrap_exception_group(sub)
            if leaf is not None:
                return leaf
    return exc


class MCPAuthenticationError(PermissionError):
    """Sanitized upstream auth rejection retaining its HTTP status for audit."""

    def __init__(
        self,
        status_code: int,
        *,
        insufficient_scope: bool = False,
        required_scope: str | None = None,
        dispatched: bool = False,
    ) -> None:
        self.status_code = status_code
        self.dispatched = dispatched
        self.insufficient_scope = insufficient_scope
        from preloop.services.audit.service import _safe_error_detail
        from preloop.services.external_approval import ScopeRefusal

        self.required_scope = _safe_error_detail(required_scope)
        super().__init__(
            ScopeRefusal(self.required_scope).reason
            if status_code == 403 and insufficient_scope
            else f"MCP server rejected authentication or authorization (HTTP {status_code}). "
            "Configure or reconnect authentication in Preloop, then rescan. "
            "Credentials cached by your local agent may require a separate sign-in."
        )


class MCPGrantDeniedError(PermissionError):
    """Fixed guidance for a grant rejected by introspection."""

    def __init__(self) -> None:
        super().__init__(
            "OAuth grant is inactive or lacks the required scope. Reconnect the account."
        )


class MCPDiscoveryError(RuntimeError):
    """Sanitized failure while establishing a session or loading tools."""


class MCPDiscoveryUnavailableError(ConnectionError):
    """A session or listing was interrupted by a transport failure."""


def describe_mcp_connection_error(exc: BaseException) -> str:
    """Explain the failure without exposing request URLs, headers or credentials."""
    cause = _unwrap_exception_group(exc)
    if isinstance(cause, OutboundBlockedError):
        return INTERNAL_ADDRESS_MESSAGE
    from preloop.services.upstream_mcp_oauth import OAuthError
    from preloop.models.crud.upstream_mcp_oauth import OAuthContextError
    from preloop.services.rest_api.errors import RestApiError, RestApiUnreachableError

    if isinstance(
        cause,
        (
            RestApiError,
            RestApiUnreachableError,
            OAuthError,
            OAuthContextError,
            MCPAuthenticationError,
            MCPGrantDeniedError,
            MCPDiscoveryError,
            MCPDiscoveryUnavailableError,
            MCPToolNotAdvertisedError,
        ),
    ):
        return str(cause)
    if isinstance(cause, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)):
        from preloop.services.external_approval import scope_refusal_detail

        refusal = scope_refusal_detail(cause)
        if refusal is not None:
            return refusal.reason
        code = cause.response.status_code
        if code in {401, 403}:
            return (
                f"MCP server rejected authentication or authorization (HTTP {code}). "
                "Configure or reconnect authentication in Preloop, then rescan. "
                "Credentials cached by your local agent may require a separate sign-in."
            )
        if code == 404:
            return (
                "MCP endpoint not found (HTTP 404). Verify the server URL and rescan."
            )
        return (
            f"MCP server returned HTTP {code}. "
            "Check the server endpoint and availability, then rescan."
        )
    if isinstance(
        cause, (httpx.TimeoutException, legacy_httpx.TimeoutException, TimeoutError)
    ):
        return "MCP server timed out. Check server availability and rescan."
    if isinstance(
        cause, (httpx.ConnectError, legacy_httpx.ConnectError, ConnectionError)
    ):
        return (
            "Could not connect to the MCP server. Check its address and network "
            "reachability from Preloop. A localhost endpoint must run where Preloop "
            "is hosted or be exposed through a reachable address."
        )
    if isinstance(
        cause, (anyio.EndOfStream, anyio.ClosedResourceError, anyio.BrokenResourceError)
    ):
        return "The connection to the MCP server closed unexpectedly."
    if isinstance(cause, MCPError):
        if _lost_response(cause):
            return f"MCP server connection interrupted (JSON-RPC {cause.code})."
        return (
            f"MCP server rejected the request (JSON-RPC {cause.code}). "
            "Verify the endpoint and MCP protocol compatibility, then rescan."
        )
    if isinstance(cause, ValidationError):
        return (
            "MCP server returned an invalid MCP response "
            f"({cause.error_count()} validation error(s)). "
            "Verify the server's MCP protocol compatibility, then rescan."
        )
    return (
        f"MCP connection failed ({type(cause).__name__}). "
        "Verify the endpoint, authentication and MCP protocol, then rescan."
    )


class MCPConnectionChangedError(PermissionError):
    """A dispatch lost its authorization during MCP session setup."""


class MCPToolNotAdvertisedError(ValueError):
    """The provider omitted a requested tool for this credential."""


class MCPToolOutcomeUnknownError(ConnectionError):
    """A dispatched tool may have executed; no transport recovery may replay it."""


class MCPReadValidationError(ValueError):
    """The SDK could not validate a read during dispatch."""

    def __init__(self) -> None:
        super().__init__(
            "Preloop could not validate the read-only MCP call. Nothing changed. "
            "Check the tool's MCP format before retrying."
        )


def _log_read_validation_error(error: ValidationError) -> None:
    """Only log known schema labels. Even locations can contain provider data."""
    fields = {
        "content",
        "text",
        "structuredContent",
        "resultType",
        "isError",
        "data",
        "mimeType",
        "uri",
        "resource",
        "annotations",
        "arguments",
        "_meta",
        "type",
    }
    kinds = {
        "missing",
        "string_type",
        "dict_type",
        "list_type",
        "bool_type",
        "literal_error",
        "value_error",
        "url_parsing",
        "extra_forbidden",
    }
    errors = error.errors(include_input=False, include_context=False, include_url=False)
    first = errors[0] if errors else None
    location = (
        ".".join(
            part for part in first["loc"] if isinstance(part, str) and part in fields
        )
        if first
        else ""
    )
    kind = first["type"] if first else ""
    logger.warning(
        "MCP read validation failed: field=%s kind=%s count=%d",
        location or "other",
        kind if kind in kinds else "other",
        error.error_count(),
    )


async def _recover_untagged_read(
    session: ClientSession, name: str, error: ValidationError
) -> types.CallToolResult:
    """Validate a legacy-shaped completed read on a modern session without replay."""
    from mcp.types.methods import validate_server_result

    if session.protocol_version != "2026-07-28" or error.error_count() != 2:
        raise error
    # The SDK validates both possible response shapes. Only accept the exact
    # missing-tag pair and ordinary result keys, never input requests or extensions.
    failures = error.errors(include_context=False, include_url=False)
    if {item["loc"] for item in failures if item["type"] == "missing"} != {
        ("CallToolResult", "resultType"),
        ("InputRequiredResult", "resultType"),
    }:
        raise error
    raw = failures[0]["input"]
    if (
        not isinstance(raw, dict)
        or "content" not in raw
        or raw.keys() - {"content", "structuredContent", "isError", "_meta"}
    ):
        raise error
    tagged = {**raw, "resultType": "complete"}
    validate_server_result("tools/call", "2026-07-28", tagged)
    result = types.CallToolResult.model_validate(tagged, by_name=False)
    if not result.is_error:
        await session.validate_tool_result(name, result)
    logger.info("Validated MCP read with missing resultType")
    return result


class MCPReadOnlyCallError(ConnectionError):
    """A read failed without changing upstream state."""

    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"The call to {tool_name} failed; it was read-only, nothing changed."
        )


def _lost_response(error: BaseException) -> bool:
    """Identify transport failures without retrying a provider's tool refusal."""
    if isinstance(error, OutboundBlockedError):
        return False
    if isinstance(error, MCPError):
        return error.code in {types.CONNECTION_CLOSED, types.REQUEST_TIMEOUT} or (
            error.code == types.INVALID_REQUEST
            and error.message == "Session terminated"
        )
    if isinstance(error, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)):
        return error.response.status_code in {500, 502, 503, 504}
    return isinstance(
        error,
        (
            ConnectionError,
            TimeoutError,
            httpx.TransportError,
            legacy_httpx.TransportError,
            anyio.EndOfStream,
            anyio.ClosedResourceError,
            anyio.BrokenResourceError,
        ),
    )


def _oauth_discovery_error(cause: Exception) -> Exception:
    """Preserve the failure category without exposing OAuth request details."""
    from preloop.models.crud.upstream_mcp_oauth import OAuthContextError
    from preloop.services.upstream_mcp_oauth import OAuthError

    if isinstance(cause, MCPGrantDeniedError):
        return MCPGrantDeniedError()
    message = describe_mcp_connection_error(cause)
    if isinstance(cause, (OAuthError, OAuthContextError, PermissionError)):
        return PermissionError(message)
    if _lost_response(cause) or (
        isinstance(cause, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError))
        and (cause.response.status_code == 429 or cause.response.status_code >= 500)
    ):
        return MCPDiscoveryUnavailableError(message)
    return MCPDiscoveryError(message)


class UpstreamToolContent(list):
    """Content blocks of an upstream ``CallToolResult``.

    Still a plain list for existing callers, but keeps ``isError`` and
    ``structuredContent`` so the proxy can forward them instead of
    flattening a tool error into a normal result.
    """

    def __init__(
        self,
        items: Any = (),
        *,
        is_error: bool = False,
        structured_content: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(items)
        self.is_error = is_error
        self.structured_content = structured_content


def is_mcp_unavailable_error(exc: BaseException) -> bool:
    """Heuristic: does ``exc`` indicate the upstream MCP server is unreachable/
    unavailable (connection refused, 5xx/502, ``Session terminated``, timeout)
    rather than a genuine tool-level error?

    Used to surface a friendly "server temporarily unavailable, please retry"
    message to agents instead of a raw exception string.

    Prefer typed exceptions over message matching. Message markers are kept
    narrow (multi-word / transport-specific phrases) so tool-level errors that
    merely mention "connection" or "unavailable" are not misclassified.
    """
    exc = _unwrap_exception_group(exc)
    if isinstance(exc, OutboundBlockedError) or str(exc) == INTERNAL_ADDRESS_MESSAGE:
        return False  # Trying again cannot help: the address is refused.
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError)):
        return True
    if isinstance(exc, (httpx.TransportError, legacy_httpx.TransportError)):
        return True
    if isinstance(exc, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)):
        response = getattr(exc, "response", None)
        return getattr(response, "status_code", 0) in (429, 500, 502, 503, 504)
    message = str(exc).lower()
    # Avoid bare tokens like "connection" / "unavailable" — those appear in
    # legitimate tool error text and would false-positive as transport failures.
    markers = (
        "session terminated",
        "bad gateway",
        "service unavailable",
        "gateway timeout",
        "connection refused",
        "connection reset",
        "connection aborted",
        "connection error",
        "temporarily unavailable",
        "server unavailable",
        "timed out",
        "timeout waiting",
        "econnrefused",
        "connect call failed",
        "all connection attempts failed",
        "status code 502",
        "status code 503",
        "status code 504",
        "http 502",
        "http 503",
        "http 504",
    )
    return any(marker in message for marker in markers)


def mcp_client_config_fingerprint(
    url: str,
    auth_type: str = "none",
    auth_config: Optional[Dict[str, Any]] = None,
    transport: str = "http-streaming",
) -> str:
    """Return a stable fingerprint of the connection config of a server.

    The pool compares it on every ``get_client`` call so a changed token,
    URL, auth type or transport rebuilds the cached client. The value only
    lives in process memory and is never logged.
    """
    payload = json.dumps(
        [
            (url or "").rstrip("/"),
            auth_type or "none",
            auth_config or {},
            transport or "http-streaming",
        ],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class MCPClient:
    """Client for communicating with an external MCP server over HTTP streaming."""

    def __init__(
        self,
        url: str,
        auth_type: str = "none",
        auth_config: Optional[Dict[str, Any]] = None,
        transport: str = "http-streaming",
    ):
        """Initialize MCP client.

        Args:
            url: Full URL of the MCP server endpoint (e.g., http://localhost:8001/mcp)
            auth_type: Type of authentication (none, bearer, api_key)
            auth_config: Authentication configuration
            transport: Transport protocol (default: http-streaming)
        """
        if transport == "runner" and type(self) is MCPClient:
            raise ValueError("A runner has no HTTP transport.")
        self.url = url.rstrip("/")
        self.auth_type = auth_type
        self.auth_config = auth_config or {}
        self.transport = transport
        self._session: Optional[ClientSession] = None
        self._exit_stack: Optional[AsyncExitStack] = None
        self._connected = False
        self.server_id: UUID | None = None
        self.connection_server_id: UUID | None = None
        self.connection_version: int | None = None
        self.grant_revision: UUID | None = None
        self.connection_id: UUID | None = None
        self.oauth_server_id: UUID | None = None
        self.oauth_version: int | None = None
        self._oauth_recovery_version: int | None = None
        self._protocol_version: str | None = None
        self._protocol_url: str | None = None
        self.config_fingerprint = mcp_client_config_fingerprint(
            url, auth_type, auth_config, transport
        )

    def _build_auth(self) -> tuple[Dict[str, str], Optional[httpx.Auth]]:
        """Build request headers and httpx auth for the configured auth type."""
        headers = {}

        # Add authentication headers
        if self.auth_type == "bearer" and "token" in self.auth_config:
            headers["Authorization"] = f"Bearer {self.auth_config['token']}"
        elif self.auth_type == "oauth" and "access_token" in self.auth_config:
            headers["Authorization"] = f"Bearer {self.auth_config['access_token']}"
        elif self.auth_type == "api_key" and "api_key" in self.auth_config:
            key_name = self.auth_config.get("key_name", "X-API-Key")
            headers[key_name] = self.auth_config["api_key"]

        # Create auth object for httpx if using bearer token
        auth = None
        bearer_token = None
        if self.auth_type == "bearer" and "token" in self.auth_config:
            bearer_token = self.auth_config["token"]
        elif self.auth_type == "oauth" and "access_token" in self.auth_config:
            bearer_token = self.auth_config["access_token"]

        if bearer_token:
            # Use httpx.Auth for bearer token
            class BearerAuth(httpx.Auth):
                def __init__(self, token: str):
                    self.token = token

                def auth_flow(self, request):
                    request.headers["Authorization"] = f"Bearer {self.token}"
                    yield request

            auth = BearerAuth(bearer_token)

        return headers, auth

    async def _identity_headers(self, correlation_id: Optional[str]) -> Dict[str, str]:
        """Preloop identity headers for one session (see upstream_identity)."""
        instance = None
        if instance_header_enabled(self.auth_config):
            instance = await asyncio.to_thread(instance_id)
        return upstream_mcp_identity_headers(
            self.auth_config, correlation_id=correlation_id, instance=instance
        )

    @asynccontextmanager
    async def _raw_session_context(
        self,
        *,
        sse_read_timeout: float = 60.0,
        correlation_id: Optional[str] = None,
    ) -> AsyncIterator[tuple[ClientSession, Any]]:
        """Create a short-lived MCP session in the current task.

        Every request of the session carries the Preloop identity headers;
        ``correlation_id`` is added when the session serves an audited call.
        Auth headers are applied after them and win on a name collision.
        """
        if self.url != self._protocol_url:
            self._protocol_version = None
        auth_headers, auth = self._build_auth()
        headers = await self._identity_headers(correlation_id)
        if not auth:  # Bearer auth goes through the httpx auth flow instead.
            headers.update(auth_headers)

        response_policy = MCPResponsePolicy()
        async with create_streamable_mcp_http_client(
            headers=headers,
            timeout=httpx.Timeout(30.0, read=sse_read_timeout),
            auth=auth,
            response_policy=response_policy,
        ) as http_client:
            async with streamable_http_client(
                url=self.url, http_client=http_client
            ) as (read_stream, write_stream):
                async with ClientSession(
                    read_stream=read_stream,
                    write_stream=write_stream,
                    read_timeout_seconds=sse_read_timeout,
                ) as session:
                    if (
                        self._protocol_version in MODERN_PROTOCOL_VERSIONS
                        or self._protocol_version is None
                    ):
                        try:
                            await session.discover()
                        except MCPError:
                            # Only a read-only probe rejected in a legacy form
                            # permits fallback. Never downgrade recognized
                            # modern errors or retry a dispatched tools/call.
                            if not response_policy.legacy_probe_rejected:
                                raise
                            await session.initialize()
                    else:
                        await session.initialize()
                    self._protocol_version = session.protocol_version
                    self._protocol_url = self.url
                    yield session, session

    async def _load_oauth(self, *, force_version: int | None = None) -> None:
        if self.oauth_server_id is None:
            return
        from preloop.services.upstream_mcp_oauth import UpstreamMCPOAuthService

        snapshot = await UpstreamMCPOAuthService().credentials(
            self.oauth_server_id,
            force_version=force_version,
            **(
                {"connection_id": self.connection_id}
                if self.connection_id is not None
                else {}
            ),
        )
        self.url = snapshot.url
        self.transport = snapshot.transport
        self.auth_config = snapshot.config
        self.oauth_version = snapshot.version
        if self.auth_config.get("introspection") is not None:
            from preloop.models.schemas.grant_introspection import IntrospectionConfig
            from preloop.services.grant_introspection import grant_introspector

            result = await grant_introspector.evaluate(
                self.auth_config.get("access_token"),
                IntrospectionConfig.model_validate(self.auth_config["introspection"]),
                server_id=str(self.oauth_server_id),
            )
            if result.deny_reason:
                raise MCPGrantDeniedError()

    async def _mark_rejected(self, version: int | None) -> None:
        """Invalidate only this exact member credential after a provider 401."""
        connection_id, server_id = self.connection_id, self.connection_server_id
        if not connection_id or not server_id:
            return
        from preloop.models.crud.upstream_connections import mark_rejected
        from preloop.services.db_executor import run_db_async

        if version is not None:
            await run_db_async(
                lambda db: mark_rejected(
                    db,
                    server_id,
                    connection_id,
                    version,
                    self.grant_revision,
                )
            )

    @asynccontextmanager
    async def _session_context(
        self,
        *,
        sse_read_timeout: float = 60.0,
        correlation_id: Optional[str] = None,
    ) -> AsyncIterator[tuple[ClientSession, Any]]:
        # A pool entry is only a handle: re-read the credential version before
        # EVERY session so another worker's rotation/disconnect takes effect.
        await self._load_oauth(force_version=self._oauth_recovery_version)
        self._oauth_recovery_version = None
        for attempt in range(2):
            version = (
                self.oauth_version if self.oauth_server_id else self.connection_version
            )
            yielded = False
            completed = False
            try:
                async with self._raw_session_context(
                    sse_read_timeout=sse_read_timeout, correlation_id=correlation_id
                ) as session:
                    yielded = True
                    yield session
                    completed = True
                return
            except BaseException as error:
                if completed:
                    # A failed close is not an authentication rejection of the
                    # operation. Leave its credential and recovery state intact.
                    raise
                cause = _unwrap_exception_group(error)
                if (
                    not yielded
                    and attempt == 0
                    and self.oauth_server_id is not None
                    and isinstance(
                        cause, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)
                    )
                    and cause.response.status_code == 401
                ):
                    await self._load_oauth(force_version=version)
                    continue
                if (
                    isinstance(
                        cause, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)
                    )
                    and cause.response.status_code == 401
                    and (not self.oauth_server_id or attempt > 0)
                ):
                    await self._mark_rejected(version)
                raise

    async def connect(self):
        """Verify the MCP server is reachable.

        The MCP SDK's streamable HTTP client owns AnyIO task groups/cancel
        scopes. Keeping that async context open in a process-wide pool can
        close it from a different request task later, producing noisy async
        generator/cancel-scope RuntimeErrors. We only pool server metadata and
        use per-operation sessions that enter and exit in the same task.
        """
        try:
            async with self._session_context(sse_read_timeout=60.0) as (
                _session,
                init_result,
            ):
                pass
            self._connected = True
            self._session = None
            self._exit_stack = None
            logger.info(
                "Connected to MCP server (protocol=%s)", init_result.protocol_version
            )
        except BaseException as e:
            target_exc = _unwrap_exception_group(e)
            logger.warning(
                "Failed to connect to MCP server: error_type=%s", type(e).__name__
            )
            self._connected = False
            if isinstance(target_exc, Exception):
                if isinstance(
                    target_exc, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)
                ) and target_exc.response.status_code in {401, 403}:
                    raise MCPAuthenticationError(
                        target_exc.response.status_code
                    ) from None
                if self.auth_type == "oauth":
                    raise _oauth_discovery_error(target_exc) from None
                raise target_exc from None
            if "cancel scope" in str(target_exc).lower() or isinstance(
                e, BaseExceptionGroup
            ):
                raise ConnectionError(
                    "MCP connection aborted during session setup"
                ) from None
            raise

    async def close(self):
        """Close the connection to the MCP server."""
        self._exit_stack = None
        self._session = None
        was_connected = self._connected
        self._connected = False
        if was_connected:
            logger.info("Closed MCP server connection")

    def is_connected(self) -> bool:
        """Check if client is connected.

        Returns:
            True if connected, False otherwise
        """
        return self._connected

    async def list_tools(self) -> List[types.Tool]:
        """List available tools from the MCP server.

        Returns:
            List of available tools

        Raises:
            RuntimeError: If not connected
        """
        if not self._connected:
            raise RuntimeError("Client not connected. Call connect() first.")

        try:
            async with self._session_context(sse_read_timeout=60.0) as (
                session,
                _init_result,
            ):
                result = await session.list_tools()
                tools = list(result.tools)
                cursors: set[str] = set()
                while result.next_cursor is not None:
                    cursor = result.next_cursor
                    if cursor in cursors:
                        raise ValueError(
                            "MCP tool inventory repeated a pagination cursor"
                        )
                    cursors.add(cursor)
                    result = await session.list_tools(
                        params=types.PaginatedRequestParams(cursor=cursor)
                    )
                    tools.extend(result.tools)
            return tools
        except BaseException as e:
            # NOTE: ExceptionGroup (py3.11) subclasses Exception, so a plain
            # `except Exception` would catch it first and re-raise verbatim as
            # "unhandled errors in a TaskGroup (N sub-exceptions)", hiding the
            # real cause (e.g. connection refused on an unreachable server).
            # Unwrap to the meaningful leaf, mirroring call_tool().
            target_exc = _unwrap_exception_group(e)

            if isinstance(
                target_exc,
                (httpx.ConnectError, legacy_httpx.ConnectError, ConnectionRefusedError),
            ):
                logger.warning(
                    "Upstream MCP tools/list could not connect: error_type=%s",
                    type(target_exc).__name__,
                )
            else:
                logger.error(
                    "Error listing MCP tools: error_type=%s rpc_code=%s",
                    type(target_exc).__name__,
                    target_exc.code
                    if isinstance(target_exc, MCPError) and type(target_exc.code) is int
                    else None,
                )

            if isinstance(target_exc, Exception):
                if isinstance(
                    target_exc, (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError)
                ) and target_exc.response.status_code in {401, 403}:
                    raise MCPAuthenticationError(
                        target_exc.response.status_code
                    ) from None
                if self.auth_type == "oauth":
                    raise _oauth_discovery_error(target_exc) from None
                raise target_exc from None

            if "cancel scope" in str(target_exc).lower() or type(e).__name__ in (
                "ExceptionGroup",
                "BaseExceptionGroup",
            ):
                raise ConnectionError(
                    "MCP server is unavailable; check connection settings"
                ) from None

            raise e

    @staticmethod
    async def _advertised_tool(session: ClientSession, name: str) -> types.Tool:
        """Load the call schema and hints on the session that will dispatch."""
        cursor = None
        seen: set[str] = set()
        for _ in range(100):
            page = await session.list_tools(
                params=types.PaginatedRequestParams(cursor=cursor)
            )
            for tool in page.tools:
                if tool.name == name:
                    return tool
            cursor = page.next_cursor
            if cursor is None:
                raise MCPToolNotAdvertisedError(
                    "This sign-in does not include the requested tool."
                )
            if cursor in seen:
                raise ValueError("MCP server returned a repeated tools cursor")
            seen.add(cursor)
        raise ValueError("MCP tool listing exceeded the page limit")

    async def call_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        correlation_id: Optional[str] = None,
        before_dispatch: Callable[[], Awaitable[bool]] | None = None,
        read_only: bool = False,
        reviewed_write: bool = False,
    ) -> UpstreamToolContent:
        """Call a tool on the MCP server.

        Args:
            tool_name: Name of the tool to call
            arguments: Tool arguments
            correlation_id: Audit correlation id of this call; sent upstream
                as ``X-Preloop-Correlation-Id`` on every request of the session
            before_dispatch: Revalidate authorization before each dispatch.
            read_only: A rule verified these specific arguments as read-only.
            reviewed_write: Never retry a reviewed mutation, even on a read hint.

        Returns:
            Content blocks, carrying the upstream ``is_error`` and
            ``structured_content``

        Raises:
            RuntimeError: If not connected
        """
        if not self._connected:
            raise RuntimeError("Client not connected. Call connect() first.")

        from preloop.services.mcp_code_reads import live_read

        binding = live_read.get()
        result = None
        for attempt in range(2):
            dispatched = False
            safe = read_only and not reviewed_write
            try:
                async with self._session_context(
                    sse_read_timeout=60.0, correlation_id=correlation_id
                ) as (session, _init_result):
                    # The SDK fetches missing output schemas *after* a successful
                    # call. Prime them here so a lost listing cannot erase a result.
                    # Modern sessions also need x-mcp-header before dispatch.
                    if (
                        binding is not None
                        or session.protocol_version in MODERN_PROTOCOL_VERSIONS
                        or self.connection_id is not None
                        or isinstance(
                            getattr(
                                getattr(session, "server_capabilities", None),
                                "tools",
                                None,
                            ),
                            types.ToolsCapability,
                        )
                    ):
                        tool = await self._advertised_tool(session, tool_name)
                        hints = tool.annotations
                        if binding is not None:
                            from preloop.services.mcp_catalogue import (
                                schema_fingerprint,
                            )
                            from preloop.services.mcp_code_reads import eligible

                            if binding != (
                                tool_name,
                                schema_fingerprint(tool.input_schema),
                            ) or not eligible(
                                tool_name,
                                hints.model_dump(by_alias=True) if hints else None,
                            ):
                                raise MCPConnectionChangedError(
                                    "Code Mode read definition changed."
                                )
                        safe = safe or bool(
                            not reviewed_write
                            and hints
                            and hints.read_only_hint is True
                            and hints.destructive_hint is not True
                        )
                    if attempt and not safe:
                        raise MCPConnectionChangedError(
                            "The tool is no longer advertised as read-only."
                        )
                    # Member OAuth credentials can rotate while opening a session.
                    # A reviewed write pins the revision used to build this handle.
                    if (
                        reviewed_write
                        and self.oauth_server_id is not None
                        and self.connection_id is not None
                        and (
                            self.connection_version is None
                            or self.oauth_version != self.connection_version
                        )
                    ):
                        raise MCPConnectionChangedError(
                            "Reviewed MCP connection changed before dispatch"
                        )
                    if before_dispatch is not None and not await before_dispatch():
                        raise MCPConnectionChangedError(
                            "Access denied: upstream connection changed before dispatch"
                        )
                    dispatched = True
                    try:
                        result = await session.call_tool(
                            name=tool_name, arguments=arguments
                        )
                    except ValidationError as validation:
                        if not safe:
                            raise
                        result = await _recover_untagged_read(
                            session, tool_name, validation
                        )
                break
            except Exception as e:
                target_exc = _unwrap_exception_group(e)
                if self.transport == "runner":
                    raise target_exc from None
                # Session shutdown cannot change an already received result.
                if result is not None:
                    logger.warning(
                        "MCP session cleanup failed after tool response: error_type=%s",
                        type(target_exc).__name__,
                    )
                    break
                if isinstance(
                    target_exc, (MCPConnectionChangedError, MCPToolNotAdvertisedError)
                ):
                    raise target_exc from None
                status = (
                    target_exc.response.status_code
                    if isinstance(
                        target_exc,
                        (httpx.HTTPStatusError, legacy_httpx.HTTPStatusError),
                    )
                    else None
                )
                logger.warning(
                    "Upstream MCP tool request failed: error_type=%s status=%s "
                    "dispatched=%s attempt=%d",
                    type(target_exc).__name__,
                    status,
                    dispatched,
                    attempt + 1,
                )
                if status in {401, 403}:
                    from preloop.services.external_approval import scope_refusal_detail

                    if status == 401:
                        self._oauth_recovery_version = self.oauth_version
                    refusal = scope_refusal_detail(target_exc)
                    raise MCPAuthenticationError(
                        status,
                        dispatched=dispatched,
                        insufficient_scope=refusal is not None,
                        required_scope=refusal.required_scope if refusal else None,
                    ) from None
                if dispatched and safe and isinstance(target_exc, ValidationError):
                    _log_read_validation_error(target_exc)
                    raise MCPReadValidationError() from None
                lost = _lost_response(target_exc)
                if (dispatched and safe) or (attempt and lost):
                    if lost and not attempt:
                        continue
                    raise MCPReadOnlyCallError(tool_name) from None
                if dispatched:
                    raise MCPToolOutcomeUnknownError(
                        "The MCP tool request was dispatched but its outcome is unknown. "
                        "It may have executed. Check the remote result before deciding "
                        "whether to invoke it again. Preloop did not replay the request."
                    ) from None
                if self.auth_type == "oauth":
                    raise _oauth_discovery_error(target_exc) from None
                raise ConnectionError(
                    describe_mcp_connection_error(target_exc)
                ) from None

        assert result is not None
        # Convert to list and extract all data
        content_list: list[Any] = []
        for item in result.content:
            # Forward known MCP block types unchanged so audio stays
            # audio and resource links are not dropped (#1151).
            if isinstance(item, _PASSTHROUGH_CONTENT_TYPES):
                content_list.append(item)
            elif hasattr(item, "text"):
                content_list.append(types.TextContent(type="text", text=item.text))
            elif hasattr(item, "data"):
                content_list.append(
                    types.ImageContent(
                        type="image",
                        data=item.data,
                        mimeType=getattr(item, "mime_type", "image/png"),
                    )
                )
            elif hasattr(item, "resource"):
                content_list.append(
                    types.EmbeddedResource(type="resource", resource=item.resource)
                )

        structured = getattr(result, "structured_content", None)
        return UpstreamToolContent(
            content_list,
            is_error=getattr(result, "is_error", False) is True,
            structured_content=(structured if isinstance(structured, dict) else None),
        )


class _RunnerSession:
    """Expose just the SDK operations used by MCPClient for tools."""

    protocol_version = "2025-06-18"
    server_capabilities = types.ServerCapabilities(tools=types.ToolsCapability())

    def __init__(self, target: "RunnerTarget") -> None:
        self.target = target
        self.pages = 0
        self.count = 0

    async def list_tools(
        self, params: types.PaginatedRequestParams | None = None
    ) -> types.ListToolsResult:
        """Bound aggregate inventory as well as each RPC."""
        self.pages += 1
        if self.pages > 16:
            raise MCPDiscoveryError("Too many runner tool pages")
        result = await self.target.request(
            "tools/list", cursor=params.cursor if params else None
        )
        page = types.ListToolsResult.model_validate(result)
        self.count += len(page.tools)
        if self.count > 1000:
            raise MCPDiscoveryError("Too many runner tools")
        return page

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> types.CallToolResult:
        """Forward just the upstream name and governed arguments."""
        result = await self.target.request("tools/call", name=name, arguments=arguments)
        return types.CallToolResult.model_validate(result)


class _RunnerClient(MCPClient):
    """Reuse the normal live schema, read and pre-dispatch checks."""

    def __init__(self, target: "RunnerTarget") -> None:
        super().__init__("", transport="runner")
        self.target = target
        self._connected = True

    @asynccontextmanager
    async def _session_context(
        self, **kwargs: Any
    ) -> AsyncIterator[tuple[ClientSession, Any]]:
        """Keep principal and generation on this invocation's handle."""
        async with asyncio.timeout(70):
            yield cast(ClientSession, _RunnerSession(self.target)), None


def _client_class(transport: str) -> type[MCPClient]:
    """Choose how a server is reached: an MCP session or plain HTTP requests."""
    from preloop.models.schemas.rest_api import REST_TRANSPORT

    if transport != REST_TRANSPORT:
        return MCPClient
    from preloop.services.rest_api.client import RestApiClient

    return RestApiClient


class MCPClientPool:
    """Pool of MCP clients for external servers.

    Reuses configuration handles without sharing a live transport across tasks.
    """

    def __init__(self):
        """Initialize the client pool."""
        self._clients: Dict[str, MCPClient] = {}
        self._locks: Dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()
        logger.info("MCPClientPool initialized")

    def _get_lock(self, server_id: str) -> asyncio.Lock:
        """Get or create a lock for a specific server.

        Args:
            server_id: ID of the MCP server

        Returns:
            Lock for the server
        """
        if server_id not in self._locks:
            self._locks[server_id] = asyncio.Lock()
        return self._locks[server_id]

    async def get_client(
        self,
        server_id: str,
        url: str,
        auth_type: str = "none",
        auth_config: Optional[Dict[str, Any]] = None,
        transport: str = "http-streaming",
        connection_id: str | None = None,
        connection_version: int | None = None,
        grant_revision: UUID | None = None,
        runner_target: "RunnerTarget | None" = None,
    ) -> MCPClient:
        """Get or create an MCP client for a server.

        Args:
            server_id: Unique ID of the MCP server
            url: Base URL of the MCP server
            auth_type: Authentication type
            auth_config: Authentication configuration
            transport: Transport protocol

        Returns:
            Connected MCP client

        Raises:
            Exception: If connection fails
        """
        if transport == "runner":
            if (
                url
                or auth_config
                or auth_type != "none"
                or runner_target is None
                or str(runner_target.server_id) != server_id
            ):
                raise ValueError("Missing or invalid runner binding")
            return _RunnerClient(runner_target)
        fingerprint = mcp_client_config_fingerprint(
            url, auth_type, auth_config, transport
        )

        key = f"{server_id}/{connection_id}" if connection_id else server_id

        if connection_id:
            fingerprint = f"{fingerprint}:{connection_version}:{grant_revision}"

        # Check if client already exists
        if key in self._clients:
            client = self._clients[key]
            if client.config_fingerprint != fingerprint:
                # The server row changed (new token, URL, auth type or
                # transport). Every caller reads the current row, so this
                # also picks up updates made on another pod.
                logger.info("MCP server config changed, rebuilding client")
                await self._close_entry(key)
            elif client.is_connected():
                return client
            else:
                # Client exists but not connected, remove it
                # Avoid logging server_id: callers may pass ids from OAuth
                # state dicts that also hold client_secret (CodeQL taint).
                logger.warning("Existing MCP client not connected, recreating")
                await self._close_entry(key)

        # Create new client with lock
        lock = self._get_lock(key)
        async with lock:
            # Double-check after acquiring lock
            existing = self._clients.get(key)
            if (
                existing is not None
                and existing.is_connected()
                and existing.config_fingerprint == fingerprint
            ):
                return existing
            if existing is not None:
                # Raced with another caller that cached a different config.
                await existing.close()
                del self._clients[key]

            # Create and connect new client
            client = _client_class(transport)(
                url=url,
                auth_type=auth_type,
                auth_config=auth_config,
                transport=transport,
            )
            client.config_fingerprint = fingerprint
            client.server_id = UUID(server_id) if transport == "rest-api" else None
            client.connection_id = UUID(connection_id) if connection_id else None
            client.connection_server_id = UUID(server_id) if connection_id else None
            client.connection_version = connection_version
            client.grant_revision = grant_revision
            if auth_type == "oauth":
                client.oauth_server_id = UUID(server_id)
            await client.connect()
            self._clients[key] = client
            logger.info("Created new MCP client")

        return client

    async def close_client(self, server_id: str) -> None:
        """Evict the discovery handle and all member handles for this server."""
        for key in list(self._clients):
            if key == server_id or key.startswith(server_id + "/"):
                await self._close_entry(key)

    async def _close_entry(self, server_id: str) -> None:
        """Close and remove a client from the pool.

        Args:
            server_id: ID of the MCP server
        """
        if server_id in self._clients:
            async with self._get_lock(server_id):
                if server_id in self._clients:
                    await self._clients[server_id].close()
                    del self._clients[server_id]
                    logger.info("Closed and removed MCP client")

    async def close_all(self):
        """Close all clients in the pool."""
        async with self._global_lock:
            for server_id in list(self._clients.keys()):
                await self.close_client(server_id)
            logger.info("Closed all MCP clients")

    def get_active_servers(self) -> List[str]:
        """Get list of server IDs with active connections.

        Returns:
            List of server IDs
        """
        return [
            server_id
            for server_id, client in self._clients.items()
            if client.is_connected()
        ]


# Global client pool instance
_client_pool: Optional[MCPClientPool] = None


def get_mcp_client_pool() -> MCPClientPool:
    """Get the global MCP client pool instance.

    Returns:
        Global MCPClientPool instance
    """
    global _client_pool
    if _client_pool is None:
        _client_pool = MCPClientPool()
    return _client_pool
