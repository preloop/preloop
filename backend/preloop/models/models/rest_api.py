"""REST API services: the API document and operations behind a server row.

A REST API is an ``mcp_server`` row with ``transport = "rest-api"``. These two
tables hold what an MCP server would answer itself: which operations exist, how
to call them and which ones an administrator published. Published operations are
copied to ``mcp_tool``, so every policy applies to them as to any MCP tool.
"""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class RestApiService(Base):
    """Settings of one REST API service, next to its ``mcp_server`` row."""

    __tablename__ = "rest_api_service"
    __table_args__ = (
        CheckConstraint(
            "spec_source IN ('url', 'upload', 'manual')",
            name="ck_rest_api_service_source",
        ),
        UniqueConstraint("mcp_server_id", name="uq_rest_api_service_server"),
    )

    mcp_server_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mcp_server.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: Refuse every method except GET and HEAD at call time, whatever rules say.
    read_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    spec_source: Mapped[str] = mapped_column(String(16), nullable=False)
    spec_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    spec_title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    spec_version: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    spec_digest: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    #: Base URLs the document names. Null when they were not read yet.
    spec_base_urls: Mapped[Optional[List[str]]] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    refreshed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RestApiOperation(Base):
    """One operation of a REST API, published as a tool only when selected."""

    __tablename__ = "rest_api_operation"
    __table_args__ = (
        UniqueConstraint(
            "mcp_server_id", "method", "path", name="uq_rest_api_operation_route"
        ),
        UniqueConstraint(
            "mcp_server_id", "tool_name", name="uq_rest_api_operation_tool"
        ),
        CheckConstraint(
            "origin IN ('spec', 'manual')", name="ck_rest_api_operation_origin"
        ),
        CheckConstraint(
            "state IN ('current', 'new', 'changed', 'removed')",
            name="ck_rest_api_operation_state",
        ),
    )

    mcp_server_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mcp_server.id", ondelete="CASCADE"),
        nullable=False,
    )
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    origin: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The reviewed definition. Calls are built from this one only.
    definition: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False)
    #: A newer definition from the API document, waiting for a review.
    pending: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    selected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    state: Mapped[str] = mapped_column(
        String(8), nullable=False, default="current", server_default="current"
    )
    #: Why Preloop cannot call this operation. Such an operation is not selectable.
    unsupported: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
