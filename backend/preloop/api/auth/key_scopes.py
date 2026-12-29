"""Route limits for API keys whose scopes are MCP scopes only.

Flow execution credentials (``create_flow_runtime_token``), runtime session
tokens and managed-agent credentials are minted with ``mcp:read`` and
``mcp:write``. Such a key is meant for the MCP endpoint and for the runtime
routes that verify their own credentials (model gateway, agent control
WebSocket, native permission checks, operator note pull, browser steps and
artifact capabilities). None of those go through the generic REST
dependency, so on that dependency an MCP-only key is denied unless the route
is on :data:`MCP_ONLY_KEY_ALLOWED_PATH_PREFIXES`.

A device-scoped key is the same idea for opt-in discovery reporting: a key
whose only scope is ``report_discovery`` may reach the discovery salt and
report routes and nothing else, so an MDM job holding it cannot read or
change the account. The MCP bearer backend and the model gateway do not
use this REST dependency, so they refuse a device-scoped key themselves.

A telemetry ingest key (scopes exactly ``telemetry:ingest``, issue #1412) is
the same idea for the OTLP/HTTP receiver: it is the credential a Claude apps
gateway's ``telemetry.forward_to`` destination carries, so it may post OTLP
exports under ``/api/v1/telemetry/otlp/`` and reach nothing else. The MCP
backend and the model gateway refuse it through
:func:`is_single_purpose_api_key`.

A Claude organization's enrollment key (scope ``enrollment:org_device``,
issue #2864) rides in the organization's managed settings, so every member
can read it. It may only claim a device token, on
:data:`CLAUDE_ORG_CLAIM_PATH`, and report a seat whose plugin could not run,
on :data:`CLAUDE_ORG_PLUGIN_MISSING_PATH`. The device token it yields (scope
``claude_org:device``) may only call the other routes under
:data:`CLAUDE_ORG_DEVICE_PATH_PREFIX`.

Keys without scopes (personal API keys) and keys with any other scope keep
their previous behaviour.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import HTTPException, Request, status

from preloop.api.auth.approval_credentials import DECISION_SCOPE, is_decision_route
from preloop.api.managed_credentials import is_runtime_key
from preloop.config import settings

logger = logging.getLogger(__name__)

MCP_SCOPE_PREFIX = "mcp:"
ENROLLMENT_PROVISION_SCOPE = "enrollment:provision"
ENROLLMENT_APPLIED_PATH = "/api/v1/agents/enrollment/applied"
ENROLLMENT_EXCHANGE_PATH = "/api/v1/agents/enrollment/exchange"


#: Scope of a Claude organization's enrollment key (``enro_``).
CLAUDE_ORG_ENROLLMENT_SCOPE = "enrollment:org_device"
#: Scope of a device token claimed with that key (``cod_``).
CLAUDE_ORG_DEVICE_SCOPE = "claude_org:device"
#: The routes an org enrollment key may call: the claim, and the report of a
#: seat whose plugin could not run (it has no device token to report with).
CLAUDE_ORG_CLAIM_PATH = "/api/v1/claude-org/devices/claim"
CLAUDE_ORG_PLUGIN_MISSING_PATH = "/api/v1/claude-org/devices/plugin-missing"
CLAUDE_ORG_ENROLLMENT_PATHS = frozenset(
    {CLAUDE_ORG_CLAIM_PATH, CLAUDE_ORG_PLUGIN_MISSING_PATH}
)
#: Routes a device token may call, other than the claim route.
CLAUDE_ORG_DEVICE_PATH_PREFIX = "/api/v1/claude-org/devices/"


def _has_scope(api_key: Any, scope: str) -> bool:
    scopes = getattr(api_key, "scopes", None)
    return isinstance(scopes, (list, tuple)) and scope in scopes


def is_claude_org_enrollment_key(api_key: Any) -> bool:
    """Any key carrying the org enrollment scope, even mixed with others."""
    return _has_scope(api_key, CLAUDE_ORG_ENROLLMENT_SCOPE)


def is_claude_org_device_key(api_key: Any) -> bool:
    """Any key carrying the Claude org device scope, even mixed with others."""
    return _has_scope(api_key, CLAUDE_ORG_DEVICE_SCOPE)


def claude_org_route_allowed(api_key: Any, method: str, path: str) -> bool:
    """Whether a Claude org enrollment key or device token may call a route.

    Args:
        api_key: A key for which :func:`is_claude_org_enrollment_key` or
            :func:`is_claude_org_device_key` holds.
        method: HTTP method.
        path: Request path.

    Returns:
        True only for the claim and plugin-missing routes (enrollment key,
        exact scopes) or another device route (device token, exact scopes).
    """
    path = path.rstrip("/")
    scopes = list(getattr(api_key, "scopes", None) or [])
    if scopes == [CLAUDE_ORG_ENROLLMENT_SCOPE]:
        return method == "POST" and path in CLAUDE_ORG_ENROLLMENT_PATHS
    if scopes == [CLAUDE_ORG_DEVICE_SCOPE]:
        return (
            path.startswith(CLAUDE_ORG_DEVICE_PATH_PREFIX)
            and path not in CLAUDE_ORG_ENROLLMENT_PATHS
        )
    return False


def is_enrollment_authority(api_key: Any) -> bool:
    """Any provisioning scope is confined, including malformed mixed scopes."""
    scopes = getattr(api_key, "scopes", None)
    return isinstance(scopes, (list, tuple)) and ENROLLMENT_PROVISION_SCOPE in scopes


#: Error code returned in ``detail.code`` when a key's scopes do not cover
#: the route.
API_KEY_SCOPE_DENIED = "api_key_scope_denied"

#: REST path prefixes an MCP-only key may reach through the generic
#: dependency. The MCP transport under ``/mcp/`` authenticates itself today;
#: the prefix is listed so a FastAPI route added under it stays reachable.
MCP_ONLY_KEY_ALLOWED_PATH_PREFIXES: tuple[str, ...] = ("/mcp/",)

#: Scope (and RBAC permission name) for opt-in discovery reporting.
DISCOVERY_REPORT_SCOPE = "report_discovery"

#: Exact REST paths a device-scoped (``report_discovery`` only) key may call.
DEVICE_KEY_ALLOWED_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/agents/discovery-salt",
        "/api/v1/agents/discovery-reports",
        # Extension content for review: the collector asks which hashes the
        # account lacks, then uploads those. Reading content is not here.
        "/api/v1/agents/extension-content/missing",
        "/api/v1/agents/extension-content",
    }
)


#: Scope for OTLP/HTTP telemetry ingest (issue #1412). Admin-only to grant.
TELEMETRY_INGEST_SCOPE = "telemetry:ingest"

#: REST path prefix a telemetry ingest key may call.
TELEMETRY_KEY_ALLOWED_PATH_PREFIX = "/api/v1/telemetry/otlp/"


def is_telemetry_ingest_api_key(api_key: Any) -> bool:
    """Return True when the key's scopes are exactly the telemetry scope.

    Args:
        api_key: API key record (or any object with a ``scopes`` attribute).

    Returns:
        True for a non-empty scope list made only of ``telemetry:ingest``.
    """
    scopes = getattr(api_key, "scopes", None)
    if not isinstance(scopes, (list, tuple)) or not scopes:
        return False
    return all(scope == TELEMETRY_INGEST_SCOPE for scope in scopes)


def is_single_purpose_api_key(api_key: Any) -> bool:
    """Return True for keys limited to one narrow REST surface.

    Device-scoped (``report_discovery``) and telemetry ingest keys. Surfaces
    that do not use the REST dependency (MCP, model gateway) refuse them.

    Args:
        api_key: API key record, or None.

    Returns:
        True when the key must be refused outside its own routes.
    """
    return (
        getattr(api_key, "scopes", None) == [DECISION_SCOPE]
        or is_device_scoped_api_key(api_key)
        or is_telemetry_ingest_api_key(api_key)
        or is_enrollment_authority(api_key)
        or is_claude_org_enrollment_key(api_key)
        or is_claude_org_device_key(api_key)
    )


def mcp_scope_allowed(scopes: Any, required_scope: str) -> bool:
    """Check an API key's exact MCP capability, independently of user roles.

    Empty scopes are legacy personal keys. Notification device metadata is
    also legacy key metadata, not an authorization scope. The existing ``*``
    grant remains unrestricted; ``mcp:write`` does not imply ``mcp:read``.
    Session and OAuth identities pass None and retain their own authorization.
    """
    if scopes is None or scopes == [] or scopes == ():
        return True
    if not isinstance(scopes, (list, tuple)):
        return False
    if all(
        isinstance(scope, dict) and set(scope) == {"device_token"} for scope in scopes
    ):
        return True
    return required_scope in scopes or "*" in scopes


def is_read_only_review_api_key(api_key: Any) -> bool:
    """Identify a review capability independently of legacy scope settings."""
    context = getattr(api_key, "context_data", None)
    return isinstance(context, dict) and context.get("read_only_review") is True


def enforce_runtime_api_key_scope(api_key: Any) -> None:
    """Keep discovery, telemetry and enrollment authority off runtime routes."""
    if is_read_only_review_api_key(api_key) or is_single_purpose_api_key(api_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": API_KEY_SCOPE_DENIED,
                "message": "This API key cannot authenticate a runtime channel.",
            },
        )


def is_device_scoped_api_key(api_key: Any) -> bool:
    """Return True when the key's scopes are exactly the discovery scope.

    Args:
        api_key: API key record (or any object with a ``scopes`` attribute).

    Returns:
        True for a non-empty scope list made only of ``report_discovery``.
    """
    scopes = getattr(api_key, "scopes", None)
    if not isinstance(scopes, (list, tuple)) or not scopes:
        return False
    return all(scope == DISCOVERY_REPORT_SCOPE for scope in scopes)


def is_mcp_only_api_key(api_key: Any) -> bool:
    """Return True when every scope on the key is an MCP scope.

    Args:
        api_key: API key record (or any object with a ``scopes`` attribute).

    Returns:
        True for a non-empty scope list made only of ``mcp:*`` strings.
    """
    scopes = getattr(api_key, "scopes", None)
    if not isinstance(scopes, (list, tuple)) or not scopes:
        return False
    return all(
        isinstance(scope, str) and scope.startswith(MCP_SCOPE_PREFIX)
        for scope in scopes
    )


def _route_allowed(path: Optional[str]) -> bool:
    if not path:
        return False
    return any(path.startswith(prefix) for prefix in MCP_ONLY_KEY_ALLOWED_PATH_PREFIXES)


def _mode_denies(api_key: Any, where: str) -> bool:
    """Apply the enforcement mode to an MCP-only key on a surface it may not use.

    This is the one place that reads ``api_key_scope_enforcement``, so the
    REST dependency and the console channels cannot drift apart.

    Args:
        api_key: The authenticated API key, or None for JWT sessions.
        where: Surface description for the log line (method and path, or a
            channel name).

    Returns:
        True when the caller must refuse the key.
    """
    if is_read_only_review_api_key(api_key):
        return True
    mode = getattr(settings, "api_key_scope_enforcement", "enforce")
    context = getattr(api_key, "context_data", None)
    if isinstance(context, dict) and context.get("builtin_agent") is True:
        return True
    if isinstance(context, dict) and context.get("flow_execution_id"):
        from preloop.schemas.flow_change import FLOW_DEFINITION_TOOLS
        from preloop.services.mcp_config_service import (
            DEFAULT_TOOL_SERVER,
            MCPConfigService,
        )

        grants = context.get("allowed_mcp_tools") or []
        if any(
            MCPConfigService.validate_tool_access(
                DEFAULT_TOOL_SERVER, tool["name"], grants
            )
            for tool in FLOW_DEFINITION_TOOLS
        ):
            # A reviewer must go through its scoped tools even on accounts
            # that allow legacy clients on generic REST and console channels.
            return True
    if mode == "off" or not is_mcp_only_api_key(api_key):
        return False
    if mode == "audit":
        logger.warning(
            "MCP-scoped API key %s (%s) used on %s; allowed by audit mode",
            getattr(api_key, "id", None),
            getattr(api_key, "name", None),
            where,
        )
        return False
    logger.info(
        "Denied MCP-scoped API key %s on %s", getattr(api_key, "id", None), where
    )
    return True


def _changes_approval_configuration(request: Request | None) -> bool:
    """Identify account writes that can change approval policy or credentials."""
    if request is None or request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return False
    parts = request.scope["path"].strip("/").split("/")
    if parts[:2] != ["api", "v1"] or len(parts) < 3:
        return False
    resource = parts[2]
    if resource in {
        "tool-configurations",
        "access-rules",
        "approval-workflows",
        "approval-routes",
        "approval-bypasses",
        "teams",
        "roles",
    }:
        return True
    if resource == "agents" and len(parts) >= 5:
        if parts[3] == "extension-policy":
            return request.method == "PUT"
        return parts[3] == "extension-approvals" or parts[4] in {
            "credentials",
            "governance",
        }
    return len(parts) >= 4 and (resource, parts[3]) in {
        # One agent must not write the instructions every other agent reads.
        ("account", "connection-note"),
        ("account", "governance"),
        ("account", "governance-defaults"),
        ("auth", "api-keys"),
        ("auth", "runtime-sessions"),
        ("policies", "upload"),
        ("policies", "versions"),
        ("tools", "registry"),
    }


def enforce_api_key_route_scope(api_key: Any, request: Optional[Request]) -> None:
    """Deny an MCP-only key on a REST route its scopes do not cover.

    Callers that authenticate without a request (optional identity lookups)
    cannot name the route, so they are denied too: the key then reads as an
    invalid credential to them, which is the safe outcome.

    Args:
        api_key: The authenticated API key.
        request: The current HTTP request, if the caller has one.

    Raises:
        HTTPException: 403 with ``detail.code`` ``api_key_scope_denied``.
    """
    if is_claude_org_enrollment_key(api_key) or is_claude_org_device_key(api_key):
        if request is not None and claude_org_route_allowed(
            api_key, request.method, request.url.path
        ):
            return
        raise HTTPException(
            403,
            detail={
                "code": API_KEY_SCOPE_DENIED,
                "message": "Claude organization device routes only",
            },
        )
    if is_enrollment_authority(api_key):
        if (
            request is not None
            and request.method == "POST"
            and request.url.path.rstrip("/") == ENROLLMENT_EXCHANGE_PATH
            and api_key.scopes == [ENROLLMENT_PROVISION_SCOPE]
        ):
            return
        raise HTTPException(
            403,
            detail={
                "code": API_KEY_SCOPE_DENIED,
                "message": "Enrollment exchange only",
            },
        )
    context = getattr(api_key, "context_data", None)
    if isinstance(context, dict) and context.get("read_only_review") is True:
        # This capability is unconditional even when legacy scope enforcement
        # is disabled/audit-only. A native shell must not replay its runtime
        # token against account/provider REST writes.
        raise HTTPException(
            403,
            detail={
                "code": API_KEY_SCOPE_DENIED,
                "message": "Read-only review runtime only",
            },
        )
    if isinstance(context, dict) and "unattended_enrollment" in context:
        if (
            request is not None
            and request.method == "POST"
            and request.url.path.rstrip("/") == ENROLLMENT_APPLIED_PATH
            and api_key.scopes == ["mcp:read", "mcp:write"]
        ):
            return
        raise HTTPException(
            403,
            detail={
                "code": API_KEY_SCOPE_DENIED,
                "message": "App runtime credential only",
            },
        )
    if getattr(api_key, "scopes", None) == [DECISION_SCOPE]:
        if is_decision_route(request) or (
            request is not None
            and request.method == "GET"
            and request.url.path.split("/")[:4]
            == ["", "api", "v1", "approval-requests"]
        ):
            return
        raise HTTPException(
            403,
            detail={"code": API_KEY_SCOPE_DENIED, "message": "Approval decisions only"},
        )
    if is_device_scoped_api_key(api_key):
        _enforce_device_key_route(api_key, request)
        return
    if is_telemetry_ingest_api_key(api_key):
        _enforce_telemetry_key_route(api_key, request)
        return
    if (
        is_mcp_only_api_key(api_key) or is_runtime_key(api_key)
    ) and _changes_approval_configuration(request):
        raise HTTPException(
            403,
            detail={
                "code": API_KEY_SCOPE_DENIED,
                "message": "Runtime credentials cannot change approval configuration.",
            },
        )
    if not is_mcp_only_api_key(api_key):
        # Checked before touching the request, so other keys pay nothing.
        return
    path = request.url.path if request is not None else None
    if _route_allowed(path):
        return
    where = (
        f"{request.method} {path}" if request is not None else "a call without request"
    )
    if not _mode_denies(api_key, where):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": API_KEY_SCOPE_DENIED,
            "message": (
                "This API key is limited to MCP scopes and cannot call this "
                "endpoint. Use a personal API key or a console session."
            ),
        },
    )


def _enforce_device_key_route(api_key: Any, request: Optional[Request]) -> None:
    """Deny a device-scoped key anywhere but the discovery reporting routes.

    Not subject to the MCP enforcement mode: the device scope is new, so
    there is no existing integration that audit mode would protect.

    Raises:
        HTTPException: 403 with ``detail.code`` ``api_key_scope_denied``.
    """
    path = request.url.path.rstrip("/") if request is not None else None
    if path in DEVICE_KEY_ALLOWED_PATHS:
        return
    logger.info(
        "Denied device-scoped API key %s on %s",
        getattr(api_key, "id", None),
        path or "a call without request",
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": API_KEY_SCOPE_DENIED,
            "message": (
                "This API key is limited to discovery reporting and cannot "
                "call this endpoint."
            ),
        },
    )


def _enforce_telemetry_key_route(api_key: Any, request: Optional[Request]) -> None:
    """Deny a telemetry ingest key anywhere but the OTLP receiver.

    Raises:
        HTTPException: 403 with ``detail.code`` ``api_key_scope_denied``.
    """
    path = request.url.path if request is not None else None
    if path is not None and path.startswith(TELEMETRY_KEY_ALLOWED_PATH_PREFIX):
        return
    logger.info(
        "Denied telemetry ingest API key %s on %s",
        getattr(api_key, "id", None),
        path or "a call without request",
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": API_KEY_SCOPE_DENIED,
            "message": (
                "This API key is limited to telemetry ingest and cannot call "
                "this endpoint."
            ),
        },
    )


def api_key_allowed_on_channel(api_key: Any, channel: str) -> bool:
    """Return whether a key may open a console channel that is not REST.

    Console WebSockets stream account events. MCP-only keys have no business
    there, so they get the same treatment as on a REST route outside the
    allow list: refused under ``enforce``, logged and allowed under ``audit``.

    Args:
        api_key: The authenticated API key, or None for JWT sessions.
        channel: Channel name used in the log line.

    Returns:
        False when the key must be refused.
    """
    context = getattr(api_key, "context_data", None)
    if (
        is_single_purpose_api_key(api_key)
        or isinstance(context, dict)
        and "unattended_enrollment" in context
    ):
        return False
    return not _mode_denies(api_key, channel)
