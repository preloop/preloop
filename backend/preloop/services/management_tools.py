"""Governed management tools using the same audit representation and policy export as REST."""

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
    name: str, filters: AuditSearch | dict[str, Any] | None, ctx: Context | None
) -> Any:
    """Apply the approval workflow before reading from the authenticated account."""
    caller = get_current_user_context()
    if not caller or not caller.user_id:
        raise ToolError("An account administrator is required")
    if caller.tool_set_unavailable or (
        caller.tool_surface and not caller.tool_surface.allows(None, name)
    ):
        raise ToolError("Denied by tool set")
    arguments = (
        {"filters": filters.model_dump(mode="json")}
        if isinstance(filters, AuditSearch)
        else filters or {}
    )
    approved, reason = await require_approval(
        tool_name=name,
        tool_source="builtin",
        account_id=caller.account_id,
        arguments=arguments,
        ctx=ctx,
        workflow_id=_rule_workflow_id_var.get(None),
        correlation_id=_correlation_id_var.get(None),
        justification=_justification_var.get(None),
    )
    if not approved:
        raise ToolError(reason or "Approval required")

    def read() -> Any:
        with get_session_factory()() as db:
            user = crud_user.get(db, id=caller.user_id, account_id=caller.account_id)
            if not user or not user.is_active or not tool_sets.can_manage(db, user):
                raise ToolError("An account administrator is required")
            config = get_tool_config_for_route(
                db, account_id=caller.account_id, tool_source="builtin", tool_name=name
            )
            if config is None or not config.is_enabled:
                raise ToolError("This management tool is disabled")
            if name not in ("search_audit_log", "export_policy"):
                from preloop.services.policy_proposals import manage

                try:
                    return manage(db, caller, name, arguments)
                except ValueError as exc:
                    raise ToolError(str(exc)) from exc
            if name == "export_policy":
                account = crud_account.get(db, id=caller.account_id)
                if account is None:
                    raise ToolError("This account is unavailable.")
                policy = export_current_policy(
                    db, account_id=account.id, include_credentials=False
                )
                return export_policy_to_yaml(
                    policy, account_name=account.organization_name or str(account.id)
                )
            if not isinstance(filters, AuditSearch):
                raise ToolError("Audit filters required")
            rows = crud_audit_log.get_by_account(
                db,
                account_id=caller.account_id,
                skip=filters.offset,
                limit=filters.limit,
                start_date=filters.start,
                end_date=filters.end,
                tool=filters.tool,
                matched_rule=filters.matched_rule,
                decision=filters.decision,
                caller=filters.caller,
            )
            from preloop.services.audit.service import get_audit_service

            results = []
            for row in rows:
                response = AuditLogResponse.model_validate(row)
                details = dict(response.details or {})
                if isinstance(details.get("tool_args"), dict):
                    details["tool_args"] = get_audit_service()._sanitize_tool_args(
                        details["tool_args"]
                    )
                    response.details = details
                results.append(response.model_dump(mode="json"))
            return results

    return await asyncio.to_thread(read)


def register_management_tools(mcp: DynamicFastMCP) -> None:
    """Register the two opt-in reads on the governed dispatcher."""

    @mcp.tool()
    async def search_audit_log(filters: AuditSearch, ctx: Context | None = None) -> Any:
        """Read a filtered page of the account audit log."""
        return await _read("search_audit_log", filters, ctx)

    from preloop.services.policy_management_tools import register_policy_tools

    register_policy_tools(mcp)

    @mcp.tool()
    async def export_policy(ctx: Context | None = None) -> Any:
        """Read the account's current policy as YAML with credentials redacted."""
        return await _read("export_policy", None, ctx)
