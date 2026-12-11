"""Management tools share the REST read model and apply governance before reading."""

from contextlib import nullcontext
from datetime import datetime, UTC
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import crud_audit_log, crud_tool_configuration
from preloop.schemas.management_tools import AuditSearch, MANAGEMENT_TOOLS
from preloop.services import management_tools
from preloop.services.dynamic_mcp_server import UserContext


@pytest.mark.asyncio
async def test_read_requires_enable_admin_and_approval(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse inactive configuration, missing admin authority and workflow denials."""
    assert all(not tool["default_enabled"] for tool in MANAGEMENT_TOOLS)
    context = UserContext(str(test_user.id), str(test_user.account_id), "member")
    monkeypatch.setattr(management_tools, "get_current_user_context", lambda: context)
    monkeypatch.setattr(
        management_tools, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    gate = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(management_tools, "require_approval", gate)
    monkeypatch.setattr(management_tools.tool_sets, "can_manage", lambda *_: False)
    with pytest.raises(ToolError, match="administrator"):
        await management_tools._read("export_policy", None, None)
    monkeypatch.setattr(management_tools.tool_sets, "can_manage", lambda *_: True)
    with pytest.raises(ToolError, match="disabled"):
        await management_tools._read("export_policy", None, None)
    for tool in MANAGEMENT_TOOLS:
        crud_tool_configuration.create(
            db_session,
            config_in=schemas.ToolConfigurationCreate(
                account_id=str(test_user.account_id),
                tool_name=tool["name"],
                is_enabled=True,
            ),
        )
    gate.return_value = (False, "Approval refused")
    with pytest.raises(ToolError, match="Approval refused"):
        await management_tools._read("export_policy", None, None)
    gate.return_value = (True, None)
    policy = await management_tools._read("export_policy", None, None)
    assert "Exported Policy" in policy
    caller = str(uuid4())
    for name in ("write", "read", "read"):
        crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            action="tool_call",
            resource_type="tool",
            resource_id=name,
            status="declined",
            details={
                "reason_code": "tool_set_denied",
                "decision": "deny",
                "api_key_id": caller,
            },
        )
    found = await management_tools._read(
        "search_audit_log",
        AuditSearch(tool="read", decision="deny", caller=caller, limit=1, offset=1),
        None,
    )
    assert (
        isinstance(found, list)
        and len(found) == 1
        and found[0]["resource_id"] == "read"
    )
    for filters in (
        AuditSearch(caller=str(uuid4())),
        AuditSearch(offset=5),
        AuditSearch(decision="allow"),
        AuditSearch(start=datetime(2030, 1, 1, tzinfo=UTC)),
    ):
        assert await management_tools._read("search_audit_log", filters, None) == []
