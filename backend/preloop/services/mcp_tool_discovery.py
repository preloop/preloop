"""MCP Tool Discovery Service.

This module provides functionality to discover and cache tools from external MCP servers.
"""

import logging
from datetime import datetime
from typing import Any, List
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.services.mcp_client_pool import (
    MCPDiscoveryUnavailableError,
    is_mcp_unavailable_error,
    get_mcp_client_pool,
    describe_mcp_connection_error,
)
from preloop.models.models.mcp_tool import MCPTool
from preloop.models.crud import crud_mcp_server, crud_mcp_tool
from preloop.services.mcp_catalogue import (
    CatalogueServer,
    CatalogueTool,
    catalogue_store,
)
from preloop.models.schemas.rest_api import REST_TRANSPORT, RestSource
from preloop.services.mcp_tool_collisions import recompute_and_audit
from preloop.services.rest_api.service import refresh

logger = logging.getLogger(__name__)


def takes_free_form_code(name: str, schema: Any, sql_setting: Any = None) -> bool:
    """Identify MCP executors with a single free-form program argument."""
    from preloop.services.code_call_profiles import code_argument

    from preloop.services.sql_inspection import sql_profile

    if code_argument(name, schema) or sql_profile(name, schema, sql_setting):
        return True
    if name not in {"exec", "execute"} or not isinstance(schema, dict):
        return False
    properties = schema.get("properties")
    if schema.get("type") != "object" or not isinstance(properties, dict):
        return False
    if len(properties) != 1 or any(k in schema for k in ("anyOf", "allOf", "oneOf")):
        return False
    key, program = next(iter(properties.items()))
    return (
        key in {"code", "script"}
        and isinstance(program, dict)
        and program.get("type") == "string"
        and program.keys() <= {"type", "description", "title", "examples", "default"}
    )


def upstream_annotations(tool: Any) -> dict[str, Any] | None:
    """Return an upstream tool's MCP annotations as a JSON-ready dict.

    Args:
        tool: An ``mcp.types.Tool`` from an upstream ``tools/list``.

    Returns:
        The SDK-decoded annotations with wire (camelCase) keys, or None
        when absent. SDK v2 ignores fields outside the annotation schema;
        dictionary inputs retain the keys they already contain.
    """
    annotations = getattr(tool, "annotations", None)
    if annotations is None:
        return None
    if isinstance(annotations, dict):
        return dict(annotations) or None
    if not isinstance(annotations, BaseModel):
        return None
    dumped = annotations.model_dump(by_alias=True, exclude_none=True, mode="json")
    return dumped or None


async def scan_mcp_server_tools(
    mcp_server_id: UUID, db: Session, user: Any = None
) -> List[MCPTool]:
    """Scan an MCP server and cache its available tools.

    After the scan, same-named tools across the account's servers are
    recomputed (#1135): the newer server's tools are marked shadowed, and
    one ``configuration_change`` audit event is written per collision set
    when ``user`` is given.

    Args:
        mcp_server_id: ID of the MCP server to scan
        db: Database session
        user: Acting user for the collision audit events (optional)

    Returns:
        List of discovered tools

    Raises:
        ValueError: If server not found
        RestApiError: If the document of a REST API cannot be read
    """
    # Get MCP server from database using CRUD layer
    mcp_server = crud_mcp_server.get(db, id=mcp_server_id)
    if not mcp_server:
        raise ValueError(f"MCP server not found: {mcp_server_id}")

    logger.info("Scanning MCP server: id=%s", mcp_server_id)

    if mcp_server.transport == REST_TRANSPORT:
        # A refresh only marks differences. Publishing them needs a review, and
        # an unreadable document does not make the API itself unhealthy.
        await refresh(db, mcp_server, RestSource())
        return crud_mcp_tool.get_by_server(db, server_id=mcp_server_id)

    local = mcp_server.transport == "runner"
    revision = mcp_server.runner_revision if local else None

    def current_settings() -> bool:
        """Serialize scan publication with replacement after the network wait."""
        if not local:
            return True
        row = crud_mcp_server.get(db, id=mcp_server_id, for_update=True)
        return bool(
            row and row.runner_revision == revision and row.status != "disabled"
        )

    try:
        from preloop.services.runner_mcp import target

        # Get client from pool
        client_pool = get_mcp_client_pool()
        options: dict[str, Any] = {}
        if mcp_server.transport == "runner":
            options["runner_target"] = target(db, mcp_server, user, scan=True)
        client = await client_pool.get_client(
            server_id=str(mcp_server_id),
            url=mcp_server.url,
            auth_type=mcp_server.auth_type,
            auth_config=mcp_server.auth_config,
            transport=mcp_server.transport,
            **options,
        )

        # List tools from the server
        discovered_tools = await client.list_tools()
        logger.info(
            f"Discovered {len(discovered_tools)} tools from server {mcp_server.name}"
        )

        if not current_settings():
            raise MCPDiscoveryUnavailableError("Runner settings changed. Rescan tools.")
        discovered_at = datetime.utcnow().isoformat()
        crud_mcp_tool.replace_inventory(
            db,
            server_id=mcp_server_id,
            tools=[
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                    "annotations": upstream_annotations(tool),
                    "discovered_at": discovered_at,
                }
                for tool in discovered_tools
            ],
        )

        # Update server scan timestamp and status
        mcp_server.last_scan_at = discovered_at
        mcp_server.status = "active"
        mcp_server.last_error = None

        # Commit all changes
        db.commit()

        # Same-named tools across the account's servers: mark the newer
        # server's tools shadowed, or un-shadow them when the owner is gone.
        recompute_and_audit(db, str(mcp_server.account_id), user)

        logger.info(
            f"Scan complete for {mcp_server.name}: {len(discovered_tools)} tools"
        )

        # Return all tools for this server using CRUD layer
        all_tools = crud_mcp_tool.get_by_server(db, server_id=mcp_server_id)
        return all_tools

    except Exception as e:
        db.rollback()
        if not current_settings():
            raise MCPDiscoveryUnavailableError(
                "Runner settings changed. Rescan tools."
            ) from None
        # Update server with error status
        was_healthy = mcp_server.status != "error"
        diagnostic = describe_mcp_connection_error(e)
        if (
            mcp_server.status == "active"
            and mcp_server.last_scan_at
            and is_mcp_unavailable_error(e)
        ):
            # A server that is away for a moment keeps its known tools: they
            # work again when it is back, without anybody scanning it again.
            crud_mcp_server.record_unreachable(
                db, server_id=mcp_server_id, reason=diagnostic
            )
            db.refresh(mcp_server)
            logger.warning("MCP server %s is unreachable", mcp_server.id)
            if local and isinstance(e, MCPDiscoveryUnavailableError):
                # The stored outage tracks the first failure, not this attempt.
                raise
            return crud_mcp_tool.get_by_server(db, server_id=mcp_server_id)
        mcp_server.status = "error"
        mcp_server.last_error = diagnostic
        db.commit()
        # An owner that turned unhealthy no longer owns its names.
        recompute_and_audit(db, str(mcp_server.account_id), user)

        logger.warning("Failed to scan MCP server %s: %s", mcp_server.name, diagnostic)
        try:
            from preloop.sync.tasks import notify_admins

            if not was_healthy:
                # Already known-unhealthy; avoid re-notifying on every rescan.
                return crud_mcp_tool.get_by_server(db, server_id=mcp_server_id)
            notify_admins(
                subject=f"MCP server scan failed: {mcp_server.name}",
                message=(
                    "Preloop could not scan configured MCP server "
                    f"{mcp_server.name}. "
                    f"The server was marked unhealthy and cached tools will be used. "
                    f"Error: {diagnostic}"
                ),
            )
        except Exception as notify_error:
            logger.debug(
                "Failed to notify admins about MCP scan failure: %s",
                notify_error,
            )

        return crud_mcp_tool.get_by_server(db, server_id=mcp_server_id)


async def get_cached_tools_for_server(
    mcp_server_id: UUID, db: Session
) -> List[MCPTool]:
    """Get cached tools for an MCP server without scanning.

    Args:
        mcp_server_id: ID of the MCP server
        db: Database session

    Returns:
        List of cached tools
    """
    tools = crud_mcp_tool.get_by_server(db, server_id=mcp_server_id)
    return tools


def _get_proxied_tools_sync(
    account_id: str, db: Session
) -> List[tuple[CatalogueServer, CatalogueTool]]:
    """List the account's enabled external tools, in ownership order.

    Used by run_in_executor() to avoid blocking the event loop. The entries are
    shared between requests and carry no credentials: they describe tools and
    do not authorize a caller.
    """
    return list(catalogue_store.get(db, account_id).enabled)


async def get_all_enabled_proxied_tools(
    account_id: str, db: Session
) -> List[tuple[CatalogueServer, CatalogueTool]]:
    """Get all enabled proxied tools for an account.

    This checks tool_configuration to see if tools have been explicitly disabled.
    By default, tools are enabled unless explicitly configured otherwise.

    Args:
        account_id: Account ID
        db: Database session

    Returns:
        List of (server, tool) description pairs for enabled tools
    """
    return _get_proxied_tools_sync(account_id, db)
