"""An account whose calls are held, for tests of corrected calls."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from mcp.types import TextContent
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.db.session import get_async_db_session
from preloop.services import dynamic_fastmcp
from preloop.services.approval_service import ApprovalService
from preloop.services.audit import async_writer, get_audit_service
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from preloop.services.mcp_client_pool import UpstreamToolContent

SCHEMA = {
    "type": "object",
    "properties": {
        "order": {"type": "string", "pattern": "^A-[0-9]+$"},
        "amount": {"type": "integer", "minimum": 1},
        "account": {"type": "string"},
        "note": {"type": "string", "maxLength": 2000},
        "speed": {"type": "string", "enum": ["normal", "fast"]},
        "items": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["order", "amount"],
    "additionalProperties": False,
}
CALL = {"order": "A-1", "amount": 120, "account": "example"}


class Shop:
    """An account whose refunds are held, and the agent that asks for them."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.account_id = uuid4()
        self.workflow_id, self.strict_id = uuid4(), uuid4()
        self.config_id, self.server_id = uuid4(), uuid4()
        self.people = [uuid4(), uuid4()]
        self.agent_id = uuid4()
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.opened: asyncio.Queue[UUID] = asyncio.Queue()
        self.answer: Callable[..., Awaitable[Any]] | None = None
        self.server: Any = None
        self.caller = self.context(self.agent_id)

    def context(self, agent_id: UUID) -> UserContext:
        """The identity of an MCP connection."""
        return UserContext(
            user_id=str(self.people[0]),
            account_id=str(self.account_id),
            username="jane",
            managed_agent_id=str(agent_id),
        )

    async def upstream(self, name: str, arguments: dict[str, Any], **_: Any) -> Any:
        """Record a call that reached the refund service."""
        self.sent.append((name, dict(arguments)))
        if self.answer is not None:
            return await self.answer(name, arguments)
        return UpstreamToolContent(
            [TextContent(type="text", text=f"refunded {arguments['amount']}")],
            is_error=False,
        )

    def call(self, **values: Any) -> asyncio.Task[Any]:
        """Send the agent's call."""
        return asyncio.create_task(
            self.server.call_tool("create_refund", {**CALL, **values})
        )

    async def held(self, **values: Any) -> tuple[asyncio.Task[Any], UUID]:
        """Send the call and wait until a person can decide it."""
        task = self.call(**values)
        opened = asyncio.create_task(self.opened.get())
        await asyncio.wait({task, opened}, timeout=15, return_when="FIRST_COMPLETED")
        assert opened.done(), task.result() if task.done() else "nothing was held"
        return task, opened.result()

    async def decide(
        self, request_id: UUID, person: int = 0, **values: Any
    ) -> models.ApprovalRequest | None:
        """Approve as one of the people, with their corrections."""
        async with get_async_db_session() as db:
            return await ApprovalService(db, "https://example.com").approve_request(
                request_id, user_id=self.people[person], channel="console", **values
            )

    async def correct(
        self, request_id: UUID, *, person: int = 0, version: int = 0, **values: Any
    ) -> models.ApprovalRequest | None:
        """Approve with changes."""
        return await self.decide(
            request_id, person, arguments_version=version, edited_arguments=values
        )

    async def status(self, request_id: UUID) -> dict[str, Any]:
        """Ask for the result as the agent."""
        tool = await self.server.get_tool("get_approval_status")
        return json.loads(await tool.fn(request_id=str(request_id)))

    def row(self, request_id: UUID) -> models.ApprovalRequest:
        """The stored request."""
        with Session(self.engine) as db:
            row = db.get(models.ApprovalRequest, request_id)
            assert row is not None
            db.expunge_all()
            return row

    def rows(self) -> list[models.ApprovalRequest]:
        """Every request, oldest first."""
        with Session(self.engine) as db:
            found = db.scalars(
                select(models.ApprovalRequest)
                .where(models.ApprovalRequest.account_id == self.account_id)
                .order_by(models.ApprovalRequest.requested_at)
            ).all()
            db.expunge_all()
            return list(found)

    def rule(self, action: str, condition: str | None, **values: Any) -> None:
        """Add an access rule that wins over the ones before."""
        with Session(self.engine) as db:
            db.add(
                models.ToolAccessRule(
                    account_id=self.account_id,
                    tool_configuration_id=self.config_id,
                    action=action,
                    condition_type="cel",
                    condition_expression=condition,
                    is_enabled=True,
                    **values,
                )
            )
            db.commit()

    def workflow(self, **values: Any) -> None:
        """Change the approval route."""
        with Session(self.engine) as db:
            row = db.get(models.ApprovalWorkflow, self.workflow_id)
            for name, value in values.items():
                setattr(row, name, value)
            db.commit()


@pytest_asyncio.fixture(name="shop")
async def shop_fixture(
    approval_db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Shop]:
    """The held tool, two approvers and two approval routes."""
    shop = Shop(approval_db_engine)
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(approval_db_engine) as db:
        db.add(models.Account(id=shop.account_id, organization_name="Example"))
        db.flush()
        for number, person in enumerate(shop.people):
            db.add(
                models.User(
                    id=person,
                    account_id=shop.account_id,
                    username=f"person-{person.hex[:8]}",
                    email=f"{person.hex[:8]}@example.com",
                    full_name=["Jane Doe", "John Roe"][number],
                    email_verified=True,
                    is_active=True,
                )
            )
        db.flush()
        owner = db.scalar(select(models.Role).where(models.Role.name == "owner"))
        for person in shop.people:
            db.add(models.UserRole(user_id=person, role_id=owner.id))
        for route, name in ((shop.workflow_id, "Review"), (shop.strict_id, "Finance")):
            db.add(
                models.ApprovalWorkflow(
                    id=route,
                    account_id=shop.account_id,
                    name=name,
                    workflow_type="simple",
                    async_approval_enabled=False,
                    approver_user_ids=shop.people,
                )
            )
        db.add(
            models.MCPServer(
                id=shop.server_id,
                account_id=shop.account_id,
                name="Shop",
                url="https://shop.example.com/mcp",
                transport="http-streaming",
                auth_type="none",
                status="active",
            )
        )
        db.flush()
        db.add(
            models.MCPTool(
                mcp_server_id=shop.server_id,
                name="create_refund",
                description="Refund an order",
                input_schema=SCHEMA,
                discovered_at=now.isoformat(),
            )
        )
        db.add(
            models.ToolConfiguration(
                id=shop.config_id,
                account_id=shop.account_id,
                tool_name="create_refund",
                tool_source="mcp",
                mcp_server_id=shop.server_id,
                approval_workflow_id=shop.workflow_id,
                is_enabled=True,
            )
        )
        db.add(
            models.ManagedAgent(
                id=shop.agent_id,
                account_id=shop.account_id,
                agent_kind="custom",
                session_source_type="custom",
                session_source_id="example-agent",
                display_name="Example agent",
                lifecycle_updated_at=now,
                last_seen_at=now,
            )
        )
        db.flush()
        db.add(
            models.ToolAccessRule(
                account_id=shop.account_id,
                tool_configuration_id=shop.config_id,
                action="require_approval",
                condition_type="cel",
                condition_expression=None,
                priority=100,
                is_enabled=True,
                approval_workflow_id=shop.workflow_id,
            )
        )
        db.commit()

    async def pending(_: ApprovalService, request: models.ApprovalRequest) -> None:
        shop.opened.put_nowait(request.id)

    # An app that another test stopped has switched the audit log off, and
    # closed the shared writer for good.
    monkeypatch.setattr(get_audit_service(), "enabled", True)
    writer = async_writer.BoundedAuditWriter()
    monkeypatch.setattr(async_writer, "writer", writer)
    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", pending)
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
    client = MagicMock(call_tool=shop.upstream)
    pool = MagicMock(get_client=AsyncMock(return_value=client))
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    shop.server = initialize_mcp_with_tools()
    monkeypatch.setattr(shop.server, "_get_current_user_context", lambda: shop.caller)
    monkeypatch.setattr(
        "preloop.services.dynamic_fastmcp_http.get_current_user_context",
        lambda: shop.caller,
    )
    try:
        yield shop
    finally:
        writer.shutdown()
        with Session(approval_db_engine) as db:
            db.delete(db.get(models.Account, shop.account_id))
            db.commit()
