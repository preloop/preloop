"""Read the inputs that choose example calls for an access preview.

Only tool identities and timestamps leave this module: never argument values,
summaries, results or credentials from history. Every read is scoped to one
account.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from .server_access import private_sql, visible_sql


@dataclass(frozen=True)
class InventoryTool:
    """One discovered tool on an active server."""

    server_id: UUID
    server_name: str
    tool_prefix: str | None
    tool_name: str
    read_only: bool


@dataclass(frozen=True)
class RecentCall:
    """The last time a principal called a tool, without its arguments."""

    server_name: str
    exposed_name: str
    last_called: datetime


def recent_calls(
    db: Session,
    account_id: UUID,
    principal_ids: list[str],
    since: datetime,
    limit: int = 20,
    *,
    principal_type: str,
    key_id: UUID | None = None,
) -> list[RecentCall]:
    """Distinct tools a principal called since ``since``, newest first.

    Args:
        db: Database session; read only.
        account_id: Account of the sessions.
        principal_ids: Runtime principal ids that stand for the subject (a
            member id, an agent id).
        since: Oldest call considered.
        limit: Most distinct tools returned.
        principal_type: Distinguish an agent from a person with the same id.
        key_id: Use only activity attributed to this issued credential.

    Returns:
        One row per (server, tool), ordered by recency then tool name.
    """
    if not principal_ids:
        return []
    activity = models.RuntimeSessionActivity
    session = models.RuntimeSession
    last = func.max(activity.timestamp).label("last")
    rows = db.execute(
        select(activity.server_name, activity.tool_name, last)
        .join(session, session.id == activity.runtime_session_id)
        .where(
            activity.account_id == account_id,
            session.account_id == account_id,
            activity.activity_type == "tool_call",
            activity.timestamp >= since,
            activity.tool_name.is_not(None),
            activity.api_key_id == key_id
            if key_id is not None
            else (session.runtime_principal_type == principal_type)
            & session.runtime_principal_id.in_(principal_ids),
        )
        .group_by(activity.server_name, activity.tool_name)
        .order_by(last.desc(), activity.tool_name, activity.server_name)
        .limit(limit)
    ).all()
    return [
        RecentCall(server or "", tool, when)
        for server, tool, when in rows
        if tool is not None
    ]


def recent_client_calls(
    db: Session, account_id: UUID, user_id: UUID, client_id: str, since: datetime
) -> list[RecentCall]:
    """Read only calls whose server-recorded caller identifies this exact app.

    Session activity has no OAuth client id. Held calls can carry a verified
    caller in rule context. Do not infer identity from summaries or arguments.
    """
    request = models.ApprovalRequest
    caller = request.rule_context["tool_set_caller"]
    last = func.max(request.requested_at).label("last")
    rows = db.execute(
        select(request.server_name, request.tool_name, last)
        .where(
            request.account_id == account_id,
            request.requested_at >= since.replace(tzinfo=None),
            request.server_name.is_not(None),
            request.api_key_id.is_(None),
            request.managed_agent_id.is_(None),
            caller["user_id"].astext == str(user_id),
            caller["client_id"].astext == client_id,
            caller["agent_id"].astext.is_(None),
            caller["api_key_id"].astext.is_(None),
        )
        .group_by(request.server_name, request.tool_name)
        .order_by(last.desc(), request.tool_name, request.server_name)
        .limit(20)
    )
    return [
        RecentCall(server, tool, when)
        for server, tool, when in rows
        if server is not None
    ]


def tool_choices(
    db: Session, account_id: UUID, *, viewer: models.User | None = None
) -> list[tuple[UUID, str, str]]:
    """List selectable identities, including inactive servers, without schemas."""
    server, tool = models.MCPServer, models.MCPTool
    return list(
        db.execute(
            select(server.id, server.name, tool.name)
            .join(tool, tool.mcp_server_id == server.id)
            .where(
                server.account_id == account_id,
                visible_sql(server, viewer)
                if viewer is not None
                else ~private_sql(server),
            )
            .order_by(server.name, tool.name, server.id)
        ).tuples()
    )


def tool_schema(
    db: Session,
    account_id: UUID,
    server_id: UUID,
    name: str,
    *,
    viewer: models.User | None = None,
) -> dict[str, Any] | None:
    """Read just one discovered definition within the same account as choices."""
    server, tool = models.MCPServer, models.MCPTool
    row = db.execute(
        select(tool.input_schema)
        .join(server, server.id == tool.mcp_server_id)
        .where(
            server.account_id == account_id,
            server.id == server_id,
            visible_sql(server, viewer) if viewer is not None else ~private_sql(server),
            tool.name == name,
        )
    ).first()
    # A discovered tool with a JSON null schema still has a visible identity.
    return (row[0] or {}) if row is not None else None


def inventory(
    db: Session, account_id: UUID, *, viewer: models.User | None = None
) -> list[InventoryTool]:
    """Discovered tools on the account's active servers, in stable order."""
    server = models.MCPServer
    tool = models.MCPTool
    rows = db.execute(
        select(server.id, server.name, server.tool_prefix, tool.name, tool.annotations)
        .join(tool, tool.mcp_server_id == server.id)
        .where(
            server.account_id == account_id,
            server.status == "active",
            visible_sql(server, viewer) if viewer is not None else ~private_sql(server),
        )
        .order_by(server.name, server.id, tool.name)
    ).all()
    return [
        InventoryTool(
            server_id,
            server_name,
            prefix,
            tool_name,
            isinstance(hints, dict) and hints.get("readOnlyHint") is True,
        )
        for server_id, server_name, prefix, tool_name, hints in rows
    ]


def rule_targets(db: Session, account_id: UUID) -> list[tuple[UUID | None, str]]:
    """Tools a saved tool rule can hold or refuse, in rule order.

    A rule is a tool configuration that routes to a workflow, carries an
    enabled access rule or is disabled. Order is creation time, then id.
    """
    config = models.ToolConfiguration
    rule = models.ToolAccessRule
    has_rule = (
        select(rule.id)
        .where(
            rule.tool_configuration_id == config.id,
            rule.account_id == account_id,
            rule.is_enabled.is_(True),
        )
        .exists()
    )
    rows = db.execute(
        select(config.mcp_server_id, config.upstream_name, config.tool_name)
        .where(
            config.account_id == account_id,
            config.tool_source == "mcp",
            or_(
                config.is_enabled.is_(False),
                config.approval_workflow_id.is_not(None),
                has_rule,
            ),
        )
        .order_by(config.created_at, config.id)
    ).all()
    targets: list[tuple[UUID | None, str]] = []
    for server_id, upstream, name in rows:
        targets.append((server_id, upstream or name))
    return targets
