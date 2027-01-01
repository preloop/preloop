"""Non-blocking feedback for exact placeholder delivery grants."""

from typing import Any

from sqlalchemy.orm import Session

from preloop.models.crud import crud_mcp_server, crud_mcp_tool
from preloop.services.mcp_tool_collisions import (
    exposed_tool_name,
    is_valid_mcp_tool_name,
)
from preloop.services.policy.schema import SensitiveDataConfig
from preloop.services.sensitive_data.recipients import (
    DestinationError,
    declared_paths,
    destination_type,
)


def _problem(
    schema: dict[str, Any], path: str, rest: bool, types: list[str]
) -> str | None:
    """Explain why a rule cannot issue a value that the path accepts."""
    try:
        kind = destination_type(schema, path, rest)
    except DestinationError as error:
        return str(error)
    if not kind:
        return "free-text or unrecognized recipient field"
    if kind not in types:
        return f"requires {kind}, which this rule does not issue"
    return None


def restore_warnings(
    db: Session, account_id: str, config: SensitiveDataConfig | None
) -> list[str]:
    """Check only the named servers against the account's visible tool inventory."""
    if not config:
        return []
    routes = [(rule, route) for rule in config.rules for route in rule.restore_to or []]
    entries = [*config.rules, *config.reference_only]
    exceptions = [
        (rule.id, route) for rule in entries for route in rule.scope.exclude_tools
    ]
    excluded = [
        (rule.id, name) for rule in entries for name in rule.scope.exclude_servers
    ]
    if not (routes or exceptions or excluded):
        return []
    names = {route.server for _, route in [*routes, *exceptions]} | {
        name for _, name in excluded
    }
    from preloop.services.runner_mcp import private

    servers = {
        server.id: server
        for server in crud_mcp_server.get_active_visible_by_account(
            db, account_id=account_id
        )
        if not private(server) and server.name in names
    }
    tools: dict[str, dict[str, tuple[dict[str, Any], bool]]] = {}
    for row in crud_mcp_tool.get_definitions(db, server_ids=list(servers)):
        server = servers[row.mcp_server_id]
        tool = exposed_tool_name(server.tool_prefix, row.name)
        if is_valid_mcp_tool_name(tool):
            tools.setdefault(server.name, {}).setdefault(
                tool, (row.input_schema, server.transport == "rest-api")
            )

    from preloop.services.mcp_config_service import DEFAULT_TOOL_SERVER

    known = {server.name for server in servers.values()} | {DEFAULT_TOOL_SERVER}
    warnings = [
        f"Rule {key!r}: unknown server exception {name!r}. Check the exact server name."
        for key, name in excluded
        if name not in known
    ]
    for key, exception in exceptions:
        if exception.server == DEFAULT_TOOL_SERVER:
            from preloop.api.endpoints.tools import BUILTIN_TOOLS

            found = any(item["name"] == exception.tool for item in BUILTIN_TOOLS)
        else:
            found = exception.tool in tools.get(exception.server, {})
        if not found:
            warnings.append(
                f"Rule {key!r}: unknown tool exception {exception.server!r} / "
                f"{exception.tool!r}. Check the server and client-visible tool name."
            )
    for rule, route in routes:
        inventory = tools.get(route.server, {})
        target = inventory.get(route.tool)
        types = config.types_for_rule(rule)
        supported = None
        for path in route.arguments:
            if target:
                schema, rest = target
                reason = _problem(schema, path, rest, types)
                if not reason:
                    continue
                if supported is None:
                    supported = (
                        ", ".join(
                            sorted(
                                candidate
                                for candidate in declared_paths(schema)
                                if not _problem(schema, candidate, rest, types)
                            )
                        )
                        or "none"
                    )
                suggestion = f"Supported paths: {supported}."
            elif inventory:
                reason = "unknown tool"
                suggestion = "Available tools: " + ", ".join(sorted(inventory)) + "."
            else:
                reason = "tool list unavailable"
                suggestion = (
                    "Check the server name and scan its tools to verify this path."
                )
            warnings.append(
                f"Rule {rule.id!r} restore_to {route.server!r} / {route.tool} / '{path}': "
                f"{reason}. {suggestion}"
            )
    return warnings
