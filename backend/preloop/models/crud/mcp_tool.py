"""CRUD operations for MCPTool model."""

from typing import Any, List, Optional, Sequence

from sqlalchemy import Row, Text, cast, delete, func, literal_column, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from .base import CRUDBase


class CRUDMCPTool(CRUDBase[models.MCPTool]):
    """CRUD operations for MCPTool model."""

    def __init__(self):
        """Initialize with the MCPTool model."""
        super().__init__(model=models.MCPTool)

    def get(self, db: Session, id: UUID) -> Optional[models.MCPTool]:
        """Retrieve an MCP tool by its ID.

        Args:
            db: The database session.
            id: The ID of the MCP tool to retrieve.

        Returns:
            The MCP tool object if found, otherwise None.
        """
        return db.query(self.model).filter(self.model.id == id).first()

    def get_by_server(
        self,
        db: Session,
        server_id: UUID,
    ) -> List[models.MCPTool]:
        """Retrieve all tools for a specific MCP server.

        Args:
            db: The database session.
            server_id: The ID of the MCP server.

        Returns:
            List of MCP tool objects.
        """
        return db.query(self.model).filter(self.model.mcp_server_id == server_id).all()

    def get_inventory_versions(
        self, db: Session, *, server_ids: Sequence[UUID]
    ) -> dict[UUID, str]:
        """Return an opaque version of each server's stored tools.

        The version covers every column of every row: PostgreSQL gives a row a
        new ``xmin`` or ``ctid`` on each write, including bulk and raw SQL
        writes that skip ``updated_at``. No schema is read.

        Args:
            db: The database session.
            server_ids: Servers already resolved as visible to the caller.

        Returns:
            Versions by server id. A server without tools is absent.
        """
        if not server_ids:
            return {}
        table = self.model.__tablename__
        row = func.concat_ws(
            ":",
            cast(self.model.id, Text),
            literal_column(f"{table}.xmin::text"),
            literal_column(f"{table}.ctid::text"),
        )
        versions = db.execute(
            select(
                self.model.mcp_server_id,
                func.md5(
                    func.string_agg(
                        row, aggregate_order_by(literal_column("','"), self.model.id)
                    )
                ),
            )
            .where(self.model.mcp_server_id.in_(server_ids))
            .group_by(self.model.mcp_server_id)
        )
        return {server_id: version for server_id, version in versions}

    def get_definitions(
        self, db: Session, *, server_ids: Sequence[UUID]
    ) -> Sequence[Row[Any]]:
        """Read the stored definitions of several servers' tools at once.

        Args:
            db: The database session.
            server_ids: Servers already resolved as visible to the caller.

        Returns:
            Rows of server id, name, description, input schema, annotations.
        """
        if not server_ids:
            return []
        return db.execute(
            select(
                self.model.mcp_server_id,
                self.model.name,
                self.model.description,
                self.model.input_schema,
                self.model.annotations,
            ).where(self.model.mcp_server_id.in_(server_ids))
        ).all()

    def replace_inventory(
        self, db: Session, *, server_id: UUID, tools: list[dict[str, Any]]
    ) -> None:
        """Stage a complete successful scan, including retirements, under a server lock."""
        db.execute(
            select(models.MCPServer.id)
            .where(models.MCPServer.id == server_id)
            .with_for_update()
        ).scalar_one()
        cached = {
            tool.name: tool for tool in self.get_by_server(db, server_id=server_id)
        }
        for values in tools:
            row = cached.pop(values["name"], None)
            if row is None:
                db.add(self.model(mcp_server_id=server_id, **values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)
        if cached:
            db.execute(
                delete(models.ToolSetMember).where(
                    models.ToolSetMember.mcp_server_id == server_id,
                    models.ToolSetMember.tool_name.in_(cached),
                )
            )
        for retired in cached.values():
            db.delete(retired)

    def get_by_servers_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        server_ids: Sequence[UUID],
    ) -> List[models.MCPTool]:
        """Read an account's selected servers' tools in one query.

        Ownership is checked in SQL even when callers have already fetched the
        account's active servers. An empty selection never widens the query.
        """
        if not server_ids:
            return []
        return (
            db.query(self.model)
            .join(models.MCPServer, self.model.mcp_server_id == models.MCPServer.id)
            .filter(
                models.MCPServer.account_id == UUID(account_id),
                self.model.mcp_server_id.in_(server_ids),
            )
            .all()
        )

    def get_by_visible_servers_for_account(
        self, db: Session, *, account_id: str, server_ids: Sequence[UUID]
    ) -> List[models.MCPTool]:
        """Read tools from selected own or H3-shared servers, without auth config."""
        from sqlalchemy import or_
        from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, extra_visible_ids

        if not server_ids:
            return []
        shared_ids = extra_visible_ids(db, account_id, VISIBLE_MCP_SERVER)
        return (
            db.query(self.model)
            .join(models.MCPServer, self.model.mcp_server_id == models.MCPServer.id)
            .filter(
                or_(
                    models.MCPServer.account_id == UUID(account_id),
                    models.MCPServer.id.in_(shared_ids),
                ),
                self.model.mcp_server_id.in_(server_ids),
            )
            .all()
        )

    def get_by_server_and_name(
        self,
        db: Session,
        server_id: UUID,
        name: str,
    ) -> Optional[models.MCPTool]:
        """Retrieve a tool by server ID and tool name.

        Args:
            db: The database session.
            server_id: The ID of the MCP server.
            name: The name of the tool.

        Returns:
            The MCP tool object if found, otherwise None.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.mcp_server_id == server_id,
                self.model.name == name,
            )
            .first()
        )

    def get_multi(
        self,
        db: Session,
        skip: int = 0,
        limit: int = 100,
    ) -> List[models.MCPTool]:
        """Retrieve multiple MCP tools.

        Args:
            db: The database session.
            skip: Number of records to skip.
            limit: Maximum number of records to return.

        Returns:
            List of MCP tool objects.
        """
        return db.query(self.model).offset(skip).limit(limit).all()

    def remove(self, db: Session, *, id: UUID) -> Optional[models.MCPTool]:
        """Remove an MCP tool by its ID.

        Args:
            db: The database session.
            id: The ID of the MCP tool to remove.

        Returns:
            The removed MCP tool object if found and deleted, otherwise None.
        """
        db_tool = db.query(self.model).filter(self.model.id == id).first()
        if db_tool:
            db.execute(
                delete(models.ToolSetMember).where(
                    models.ToolSetMember.mcp_server_id == db_tool.mcp_server_id,
                    models.ToolSetMember.tool_name == db_tool.name,
                )
            )
            db.delete(db_tool)
            db.commit()
        return db_tool

    def remove_by_server(self, db: Session, *, server_id: UUID) -> int:
        """Remove all tools for a specific MCP server.

        Args:
            db: The database session.
            server_id: The ID of the MCP server.

        Returns:
            The number of tools deleted.
        """
        db.execute(
            delete(models.ToolSetMember).where(
                models.ToolSetMember.mcp_server_id == server_id,
                models.ToolSetMember.tool_name.is_not(None),
            )
        )
        count = (
            db.query(self.model).filter(self.model.mcp_server_id == server_id).delete()
        )
        db.commit()
        return count

    def unambiguous_legacy_route(
        self, db: Session, *, account_id: str, exposed_name: str
    ) -> Optional[UUID]:
        """Resolve a pre-route-binding approval only when inventory is unambiguous.

        Include shadowed tools: a collision must not let an old unbound grant
        transfer to whichever server happens to own the exposed name now.
        """
        from . import crud_mcp_server

        server_ids = [
            server.id
            for server in crud_mcp_server.get_active_visible_by_account(
                db, account_id=account_id
            )
        ]
        if not server_ids:
            return None
        rows = (
            db.query(
                self.model.mcp_server_id, self.model.name, models.MCPServer.tool_prefix
            )
            .join(models.MCPServer, self.model.mcp_server_id == models.MCPServer.id)
            .filter(self.model.mcp_server_id.in_(server_ids))
            .all()
        )
        matches = {
            server_id
            for server_id, name, prefix in rows
            if (f"{prefix}_{name}" if prefix else name) == exposed_name
        }
        return next(iter(matches)) if len(matches) == 1 else None

    def get_tool_names_by_server_ids(
        self,
        db: Session,
        server_ids: List[UUID],
    ) -> List[str]:
        """Distinct exposed tool names for a set of MCP servers.

        The exposed name is ``<tool_prefix>_<name>`` on a server with a prefix.
        Shadowed tools are left out: an older server owns the name (#1135).
        """
        if not server_ids:
            return []
        rows = (
            db.query(self.model.name, models.MCPServer.tool_prefix)
            .join(models.MCPServer, self.model.mcp_server_id == models.MCPServer.id)
            .filter(
                self.model.mcp_server_id.in_(server_ids),
                self.model.shadowed.is_(False),
            )
            .all()
        )
        names: List[str] = []
        for name, prefix in rows:
            if not name:
                continue
            exposed = f"{prefix}_{name}" if prefix else name
            if exposed not in names:
                names.append(exposed)
        return names


crud_mcp_tool = CRUDMCPTool()


def inspection_route(
    db: Session, account_id: UUID, server_id: UUID, upstream_name: str
) -> tuple[str, dict[str, Any]] | None:
    """Read the current upstream URL and schema for one account's execute tool."""
    row = (
        db.query(models.MCPServer.url, models.MCPTool.input_schema)
        .join(models.MCPTool, models.MCPTool.mcp_server_id == models.MCPServer.id)
        .filter(
            models.MCPServer.account_id == account_id,
            models.MCPServer.id == server_id,
            models.MCPTool.name == upstream_name,
        )
        .one_or_none()
    )
    return (row[0], row[1]) if row else None
