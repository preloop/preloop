"""Bulk reads for evaluating the rules of many MCP tools in one request."""

from collections import defaultdict
from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from preloop.models import models


def configurations(
    db: Session,
    account_id: UUID,
    server_ids: Collection[UUID],
    names: Collection[str] = (),
) -> tuple[
    dict[tuple[UUID, str], models.ToolConfiguration],
    dict[UUID, list[models.ToolAccessRule]],
]:
    """Read account-wide tool configurations and all their rules in order.

    Args:
        db: Database session, read only.
        account_id: Account that owns the configurations and rules.
        server_ids: Servers whose tools are evaluated.
        names: Upstream names to read, or every tool of those servers.

    Returns:
        Configurations by server and upstream name, and rules by configuration,
        including the ones that are turned off.
    """
    config, rule = models.ToolConfiguration, models.ToolAccessRule
    scope = [
        config.account_id == account_id,
        config.tool_source == "mcp",
        config.mcp_server_id.in_(server_ids),
        config.managed_agent_id.is_(None),
        config.upstream_name.is_not(None),
    ]
    if names:
        scope.append(config.upstream_name.in_(names))
    configs = {
        (row.mcp_server_id, str(row.upstream_name)): row
        for row in db.scalars(
            select(config)
            .options(defer(config.tool_schema), defer(config.tool_description))
            .where(*scope)
        )
        if row.mcp_server_id is not None
    }
    rules: dict[UUID, list[models.ToolAccessRule]] = defaultdict(list)
    for row in db.scalars(
        select(rule)
        .join(config, config.id == rule.tool_configuration_id)
        .where(*scope, rule.account_id == account_id)
        .order_by(rule.priority.asc(), rule.id)
    ):
        rules[row.tool_configuration_id].append(row)
    return configs, dict(rules)


def registry_states(
    db: Session, account_id: UUID, server_ids: Collection[UUID]
) -> dict[tuple[UUID, str], str]:
    """Read which of these servers' tools were reviewed when first seen."""
    entry = models.ToolRegistryEntry
    rows = db.execute(
        select(entry.mcp_server_id, entry.tool_name, entry.state).where(
            entry.account_id == account_id,
            entry.tool_source == "mcp",
            entry.mcp_server_id.in_(server_ids),
        )
    )
    return {(server, name): state for server, name, state in rows if server}
