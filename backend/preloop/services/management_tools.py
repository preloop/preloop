"""Read-only management tools using the same audit representation and policy export as REST."""

import asyncio
from typing import Any

from fastmcp import Context
from fastmcp.exceptions import ToolError

from preloop.api.endpoints.audit import AuditLogResponse
from preloop.models.crud import crud_account, crud_audit_log, crud_user, tool_sets
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.models.db.session import get_session_factory
from preloop.schemas.management_tools import AuditSearch
from preloop.services.approval_helper import require_approval
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    _correlation_id_var,
    _justification_var,
    _rule_workflow_id_var,
)
from preloop.services.dynamic_fastmcp_http import get_current_user_context
from preloop.services.policy import export_current_policy, export_policy_to_yaml


async def _read(
    name: str, filters: AuditSearch | None, ctx: Context | None
) -> str | list[dict[str, Any]]:
    """Apply the approval workflow before reading from the authenticated account."""
    caller = get_current_user_context()
    if not caller or not caller.user_id:
        raise ToolError("An account administrator is required")
    approved, reason = await require_approval(
        tool_name=name,
        tool_source="builtin",
        account_id=caller.account_id,
        arguments={"filters": filters.model_dump(mode="json")} if filters else {},
        ctx=ctx,
        workflow_id=_rule_workflow_id_var.get(None),
        correlation_id=_correlation_id_var.get(None),
        justification=_justification_var.get(None),
    )
    if not approved:
        raise ToolError(reason or "Approval required")

    def read() -> str | list[dict[str, Any]]:
        with get_session_factory()() as db:
            user = crud_user.get(db, id=caller.user_id, account_id=caller.account_id)
            if not user or not user.is_active or not tool_sets.can_manage(db, user):
                raise ToolError("An account administrator is required")
            config = get_tool_config_for_route(
                db, account_id=caller.account_id, tool_source="builtin", tool_name=name
            )
            if config is None or not config.is_enabled:
                raise ToolError("This management tool is disabled")
            if filters is None:
                account = crud_account.get(db, id=caller.account_id)
                policy = export_current_policy(
                    db, account_id=account.id, include_credentials=False
                )
                return export_policy_to_yaml(
                    policy, account_name=account.organization_name or str(account.id)
                )
            rows = crud_audit_log.get_by_account(
                db,
                account_id=caller.account_id,
                skip=filters.offset,
                limit=filters.limit,
                start_date=filters.start,
                end_date=filters.end,
                resource_id=filters.tool,
                resource_type="tool" if filters.tool else None,
                decision=filters.decision,
                caller=filters.caller,
            )
            return [
                AuditLogResponse.model_validate(row).model_dump(mode="json")
                for row in rows
            ]

    return await asyncio.to_thread(read)


def register_management_tools(mcp: DynamicFastMCP) -> None:
    """Register the two opt-in reads on the governed dispatcher."""

    @mcp.tool()
    async def search_audit_log(filters: AuditSearch, ctx: Context | None = None) -> Any:
        """Read a filtered page of the account audit log."""
        return await _read("search_audit_log", filters, ctx)

    @mcp.tool()
    async def export_policy(ctx: Context | None = None) -> Any:
        """Read the account's current policy as YAML with credentials redacted."""
        return await _read("export_policy", None, ctx)
