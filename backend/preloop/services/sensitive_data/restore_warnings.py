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
    if not routes:
        return []
    names = {route.server for _, route in routes}
    servers = {
        server.id: server
        for server in crud_mcp_server.get_active_visible_by_account(
            db, account_id=account_id
        )
        if server.name in names
    }
    tools: dict[str, dict[str, tuple[dict[str, Any], bool]]] = {}
    for row in crud_mcp_tool.get_definitions(db, server_ids=list(servers)):
        server = servers[row.mcp_server_id]
        tool = exposed_tool_name(server.tool_prefix, row.name)
        if is_valid_mcp_tool_name(tool):
            tools.setdefault(server.name, {}).setdefault(
                tool, (row.input_schema, server.transport == "rest-api")
            )

    warnings = []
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
