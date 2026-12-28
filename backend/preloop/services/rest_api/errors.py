"""Errors of REST API services. Messages are safe to show and to log."""

from preloop.services.mcp_client_pool import MCPConnectionChangedError


class RestApiError(ValueError):
    """The document, address or request is not usable. The text says why."""


class RestApiUnreachableError(ConnectionError):
    """The API could not be reached, so nothing was sent."""


class RestApiRefusedError(MCPConnectionChangedError):
    """Preloop refused the call before sending it."""
