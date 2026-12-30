"""Account-owned tool definitions for Code Mode, without server credentials."""

from collections.abc import Iterator
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models


def inventory(
    db: Session,
    account_id: UUID,
    tool_ids: list[UUID] | None = None,
    *,
    viewer_id: UUID | None = None,
) -> Iterator[tuple[models.MCPTool, str, UUID]]:
    """Read only active, unshadowed MCP routes owned by this account."""
    server, tool = models.MCPServer, models.MCPTool
    statement = (
        select(tool, server.name, server.grant_revision)
        .join(server, server.id == tool.mcp_server_id)
        .where(
            server.account_id == account_id,
            server.status == "active",
            server.transport.in_(("http-streaming", "sse", "runner")),
            tool.shadowed.is_(False),
            tool.annotations.contains({"readOnlyHint": True}),
        )
    )
    if viewer_id is not None:
        statement = statement.where(
            (server.transport != "runner")
            | server.runner_shared
            | (server.owner_user_id == viewer_id)
        )
    if tool_ids is not None:
        if not tool_ids:
            return
        statement = statement.where(tool.id.in_(tool_ids))
    for row, name, revision in db.execute(statement):
        yield row, name, revision
