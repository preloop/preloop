"""Call a published operation with the interface of an MCP client.

The gateway has already applied rules, approvals and tool sets when it gets
here. What is left is the HTTP request, and two checks that must not depend on
anything cached: which definition is published now, and whether the service is
read-only.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import logging
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any, Dict, List, Optional
from uuid import UUID

import httpx
from mcp import types

from preloop.models.schemas.rest_api import (
    RestOperation,
    header_identity,
    is_read,
)
from preloop.services.mcp_client_pool import (
    MCPAuthenticationError,
    MCPClient,
    MCPConnectionChangedError,
    MCPReadOnlyCallError,
    MCPToolOutcomeUnknownError,
    UpstreamToolContent,
)
from preloop.services.rest_api.errors import (
    RestApiError,
    RestApiRefusedError,
    RestApiUnreachableError,
)
from preloop.services.rest_api.network import (
    PRIVATE_QUERY,
    http_client,
    origin,
    read_limited,
)
from preloop.services.rest_api.request import (
    Credential,
    PreparedRequest,
    build_url,
    credential,
    credential_query,
    prepare,
)

logger = logging.getLogger(__name__)

REQUEST_SECONDS = 30.0
#: Whole exchange, including a slowly trickling body.
TOTAL_SECONDS = 60.0
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_ERROR_CHARS = 8000

_TEXT_TYPES = (
    "application/xml",
    "application/yaml",
    "application/x-yaml",
    "application/javascript",
    "application/graphql",
    "application/x-www-form-urlencoded",
)
#: Encodings an answer may name. Other codecs of Python are not for text, and some
#: take quadratic time.
_CHARSETS = (
    "ascii",
    "big5",
    "cp",
    "euc",
    "gb",
    "iso8859",
    "koi8",
    "mac",
    "shift_jis",
    "utf",
)
#: Headers of a HEAD answer worth returning. Cookies and tokens never are.
_HEAD_HEADERS = ("content-type", "content-length", "last-modified", "etag")


class RestAuthenticationError(MCPAuthenticationError):
    """The API answered 401 to the saved credential."""

    def __init__(self) -> None:
        super().__init__(401, dispatched=True)
        self.args = (
            "The API rejected the saved credential (HTTP 401). "
            "Replace the credential in Preloop, then try again.",
        )


class RestApiClient(MCPClient):
    """One REST API service with one credential."""

    async def connect(self) -> None:
        """Nothing to open: every call is one request."""
        self._connected = True

    async def list_tools(self) -> List[types.Tool]:
        """Published operations, read from the database rather than the API."""
        from preloop.models.crud import crud_mcp_tool
        from preloop.services.db_executor import run_db_async

        server_id = self._server_id()

        def load(db: Any) -> list[types.Tool]:
            return [
                types.Tool(
                    name=tool.name,
                    description=tool.description,
                    input_schema=tool.input_schema,
                    annotations=types.ToolAnnotations.model_validate(
                        tool.annotations or {}
                    ),
                )
                for tool in crud_mcp_tool.get_by_server(db, server_id=server_id)
            ]

        tools: list[types.Tool] = await run_db_async(load)
        return tools

    def _server_id(self) -> UUID:
        if self.server_id is None:
            raise RuntimeError("A REST API client needs its server.")
        return self.server_id

    async def _operation(self, tool_name: str) -> RestOperation:
        """Load the published definition and refuse writes on a read-only service."""
        from preloop.models.crud import crud_rest_api
        from preloop.services.db_executor import run_db_async

        server_id = self._server_id()
        found = await run_db_async(
            lambda db: crud_rest_api.published(
                db, server_id=server_id, tool_name=tool_name
            )
        )
        if found is None:
            raise RestApiRefusedError(
                "This operation is no longer published by the service."
            )
        base_url, read_only, definition = found
        if base_url.rstrip("/") != self.url:
            raise RestApiRefusedError(
                "The service address changed before the call was sent."
            )
        operation = RestOperation.model_validate(definition)
        if read_only and not is_read(operation.method):
            raise RestApiRefusedError(
                f"This service is read-only in Preloop, so {operation.method} "
                "requests are refused. An administrator can change that in the "
                "service settings."
            )
        return operation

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
        """Send one request. It is never repeated.

        Args:
            tool_name: Name of the published operation, without a prefix.
            arguments: Tool arguments.
            correlation_id: Unused. Preloop identity is not sent to the API.
            before_dispatch: Rechecks authorization right before sending.
            read_only: Unused. The HTTP method decides.
            reviewed_write: Unused. No request is ever repeated.

        Returns:
            The answer as text.

        Raises:
            RestApiRefusedError: Preloop did not send the request.
            RestAuthenticationError: The API rejected the credential.
            MCPReadOnlyCallError: A read failed. Nothing changed.
            MCPToolOutcomeUnknownError: A write was sent and its answer was lost.
        """
        operation = await self._operation(tool_name)
        request = prepare(operation, arguments)
        auth = credential(self.auth_type, self.auth_config)
        url = build_url(self.url, request, auth)
        if origin(url) != origin(self.url):
            raise RestApiRefusedError("The arguments point to another host.")
        if before_dispatch is not None and not await before_dispatch():
            raise MCPConnectionChangedError(
                "Access denied: service settings changed before the call"
            )
        # A review can finish while the authorization is checked.
        if await self._operation(tool_name) != operation:
            raise RestApiRefusedError("The operation changed before the call was sent.")
        return await self._send(tool_name, request, url, auth)

    async def _send(
        self, tool_name: str, request: PreparedRequest, url: str, auth: Credential
    ) -> UpstreamToolContent:
        reading = is_read(request.method)
        headers = {
            "Accept": "application/json, text/*;q=0.8, */*;q=0.1",
            "Accept-Encoding": "gzip",
            "User-Agent": "Preloop",
            **request.headers,
        }
        own = {header_identity(name) for name in auth.headers}
        headers = {k: v for k, v in headers.items() if header_identity(k) not in own}
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                async with http_client(REQUEST_SECONDS) as client:
                    async with client.stream(
                        request.method,
                        url,
                        headers={**headers, **auth.headers},
                        content=request.content,
                        extensions={PRIVATE_QUERY: credential_query(auth)},
                    ) as response:
                        if response.status_code == 401:
                            await self._mark_rejected(self.connection_version)
                            raise RestAuthenticationError
                        result = await _result(response, request.method)
                        return _masked(result, auth)
        except (RestApiUnreachableError, RestAuthenticationError):
            # The second one is a PermissionError, and so an OSError.
            raise
        except RestApiError as error:
            # Raised by the network policy, or by an answer that cannot be read.
            raise RestApiRefusedError(str(error)) from None
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
            logger.warning("REST API unreachable: %s", type(error).__name__)
            raise RestApiUnreachableError(
                "Could not connect to the API, so nothing was sent."
            ) from None
        except (httpx.HTTPError, OSError, TimeoutError) as error:
            logger.warning("REST API request failed: %s", type(error).__name__)
            if reading:
                raise MCPReadOnlyCallError(tool_name) from None
            raise MCPToolOutcomeUnknownError(
                f"The {request.method} request was sent but its answer was lost. It "
                "may have been carried out. Check the result in the service before "
                "you try again. Preloop did not repeat it."
            ) from None


def _masked(content: UpstreamToolContent, auth: Credential) -> UpstreamToolContent:
    """Hide the credential in everything the agent reads, then cut long errors."""
    for item in content:
        text = item.text
        for secret in auth.secrets:
            text = text.replace(secret, "***")
        item.text = text[:MAX_ERROR_CHARS] if content.is_error else text
    return content


async def _result(response: httpx.Response, method: str) -> UpstreamToolContent:
    """Turn an answer into tool content."""
    status = response.status_code
    label = f"HTTP {status}"
    try:
        label = f"{label} {HTTPStatus(status).phrase}"
    except ValueError:
        pass
    if 300 <= status < 400 and status != 304:
        return _text(
            f"{label}. The API redirects this request. Preloop does not follow "
            "redirects, because they could take the credential to another host. "
            "Check the base URL of the service.",
            error=True,
        )
    if method == "HEAD":
        shown = {
            name: response.headers[name]
            for name in _HEAD_HEADERS
            if name in response.headers
        }
        answer = {"status": status, "headers": shown}
        return _text(json.dumps(answer), error=status >= 400)
    try:
        body = await read_limited(response, MAX_RESPONSE_BYTES)
    except RestApiError as error:
        return _text(f"{label}. {error}{_carried_out(method, status)}", error=True)
    if body is None:
        return _text(
            f"{label}. The answer is larger than 1 MB and was discarded. Ask for "
            f"fewer records or fields.{_carried_out(method, status)}",
            error=True,
        )
    if not body:
        return _text(label, error=status >= 400)
    kind = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    text = _decode(response, body, kind)
    if text is None:
        return _text(
            f"{label}. The answer is {kind or 'binary data'} ({len(body)} bytes). "
            "Preloop returns only JSON and text.",
            error=status >= 400,
        )
    if status >= 400:
        return _text(f"{label}\n{text}", error=True)
    # Text only: output filters shape text, and structured content passes them.
    return _text(text)


def _carried_out(method: str, status: int) -> str:
    """A discarded answer to a write still means that the write happened."""
    if is_read(method) or status >= 300:
        return ""
    return f" The {method} request was carried out."


def _decode(response: httpx.Response, body: bytes, kind: str) -> str | None:
    """Text of the body, or None for binary data."""
    if kind and not (
        kind.startswith("text/")
        or "json" in kind
        or kind.endswith("+xml")
        or kind in _TEXT_TYPES
    ):
        return None
    try:
        charset = codecs.lookup(response.charset_encoding or "utf-8").name
        if not charset.startswith(_CHARSETS):
            charset = "utf-8"
        return body.decode(charset, errors="strict")
    except (LookupError, UnicodeDecodeError):
        return body.decode("utf-8", errors="replace") if kind else None


def _text(text: str, *, error: bool = False) -> UpstreamToolContent:
    return UpstreamToolContent(
        [types.TextContent(type="text", text=text)], is_error=error
    )
