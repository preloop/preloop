"""Opt-in MCP tools for the account's connection note."""

from typing import Annotated, Any
from uuid import UUID

from fastmcp import Context
from fastmcp.exceptions import ToolError
from pydantic import ValidationError, WithJsonSchema
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_approval_request,
    crud_approval_workflow,
    crud_user,
)
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.schemas.connection_note import AgentNoteUpdate, ConnectionNoteResponse
from preloop.services import dynamic_fastmcp_http
from preloop.services.approval_helper import _last_approval_meta_var, require_approval
from preloop.services.connection_note import permitted_account, replace_note
from preloop.services.db_executor import run_db_async
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    _bypass_approval_var,
    _correlation_id_var,
    _rule_context_var,
    _rule_workflow_id_var,
)
from preloop.services.dynamic_mcp_server import UserContext
from preloop.tools.builtin_defs import (
    READ_NOTE,
    READ_NOTE_TOOL,
    WRITE_NOTE,
    WRITE_NOTE_TOOL,
)

_FIELDS = WRITE_NOTE_TOOL["schema"]["properties"]


def _caller(name: str) -> UserContext:
    """Bind the call to an authenticated member and the selected tool set."""
    caller = dynamic_fastmcp_http.get_current_user_context()
    if not caller or not caller.user_id:
        raise ToolError("A member of this account is required.")
    if caller.tool_set_unavailable or (
        caller.tool_surface and not caller.tool_surface.allows(None, name)
    ):
        raise ToolError("Denied by tool set.")
    return caller


def _authorize(
    db: Session, caller: UserContext, name: str
) -> tuple[models.User, models.Account, models.ToolConfiguration]:
    """Recheck the member and explicit opt-in before and after the wait."""
    permission = "view_tools" if name == READ_NOTE else "manage_tools"
    user = crud_user.get(db, id=caller.user_id, account_id=caller.account_id)
    if not user or not (account := permitted_account(db, user, permission)):
        raise ToolError(
            f"The calling member needs {permission} permission for this note."
        )
    config = get_tool_config_for_route(
        db, account_id=caller.account_id, tool_source="builtin", tool_name=name
    )
    if not config or not config.is_enabled:
        raise ToolError("This note tool is disabled.")
    return user, account, config


def register_note_tools(mcp: DynamicFastMCP) -> None:
    """Keep reading separate so a read-only tool set cannot propose changes."""

    @mcp.tool(description=READ_NOTE_TOOL["description"])
    async def get_connection_note(ctx: Context | None = None) -> dict[str, Any]:
        """Read the latest note, respecting any additional approval rules."""
        caller = _caller(READ_NOTE)

        def read(db: Session) -> dict[str, Any]:
            _, account, _ = _authorize(db, caller, READ_NOTE)
            return ConnectionNoteResponse(
                note=account.mcp_connection_note or ""
            ).model_dump()

        approved, message = await require_approval(
            tool_name=READ_NOTE,
            tool_source="builtin",
            account_id=caller.account_id,
            arguments={},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
        )
        if not approved:
            raise ToolError(message or "Approval required.")
        return await run_db_async(read)

    @mcp.tool(description=WRITE_NOTE_TOOL["description"])
    async def update_connection_note(
        note: Annotated[str, WithJsonSchema(_FIELDS["note"])],
        reason: Annotated[str, WithJsonSchema(_FIELDS["reason"])],
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Only the live call retains the exact reviewed proposal and revision."""
        caller = _caller(WRITE_NOTE)
        if _bypass_approval_var.get(False):
            raise ToolError("Note changes cannot be replayed. Please ask again.")
        try:
            proposal = AgentNoteUpdate(note=note, reason=reason)
        except ValidationError as exc:
            raise ToolError(
                "Invalid note or reason. Use plain text, up to 2,000 characters for "
                "the note and 1 to 200 for the required reason."
            ) from exc

        selected = _rule_workflow_id_var.get(None)

        def prepare(db: Session) -> tuple[str, UUID | None, str]:
            _, account, config = _authorize(db, caller, WRITE_NOTE)
            route = selected or config.approval_workflow_id
            if not route:
                default = crud_approval_workflow.get_default(db, caller.account_id)
                if not default:
                    raise ToolError(
                        "Configure an approval route for a tool manager first."
                    )
                route = default.id
            return (
                account.mcp_connection_note or "",
                account.mcp_note_revision,
                str(route),
            )

        before, revision, workflow = await run_db_async(prepare)
        arguments = {"current_note": before, **proposal.model_dump()}
        approved, message = await require_approval(
            tool_name=WRITE_NOTE,
            tool_source="builtin",
            account_id=caller.account_id,
            arguments=arguments,
            ctx=ctx,
            workflow_id=workflow,
            correlation_id=_correlation_id_var.get(None),
            rule_context={
                **(_rule_context_var.get(None) or {}),
                "connection_note_review": True,
                "approval_behavior": "every_call",
            },
            original_call_only=True,
        )
        if not approved:
            raise ToolError(message or "A tool manager must approve this change.")

        decision = _last_approval_meta_var.get(None)
        if not decision or decision["status"] != "approved":
            raise ToolError("A fresh human approval is required. Please ask again.")
        approval_id = UUID(decision["request_id"])

        def apply(db: Session) -> str:
            user, _, _ = _authorize(db, caller, WRITE_NOTE)
            # Recheck the stored decision as well as the live call. A generic
            # approval or a redacted argument copy cannot authorize this write.
            review = crud_approval_request.get(
                db, id=approval_id, account_id=caller.account_id
            )
            if (
                not review
                or review.status != "approved"
                or review.tool_name != WRITE_NOTE
                or (review.rule_context or {}).get("connection_note_review") is not True
                or review.tool_args != arguments
                or review.auto_approved_reason
                or review.decided_by_ai
                or not any(
                    v.get("decision") == "approved"
                    and v.get("user_id") not in (None, "anonymous")
                    for v in review.responses or []
                )
            ):
                raise ToolError(
                    "This note needs a fresh human review. Please ask again."
                )
            actor = {
                key: str(value)
                for key in (
                    "managed_agent_id",
                    "runtime_principal_id",
                    "oauth_client_id",
                    "flow_id",
                    "runtime_session_id",
                )
                if (value := getattr(caller, key, None))
            }
            if caller.api_key_id:
                actor["agent_key_id"] = str(caller.api_key_id)
            actor["approval_id"] = str(approval_id)
            actor["agent"] = (
                review.managed_agent_name
                or caller.runtime_principal_name
                or caller.api_key_name
                or "MCP client"
            )
            try:
                return replace_note(
                    db,
                    user,
                    proposal,
                    reviewed=(before, revision),
                    attribution={**actor, "reason": proposal.reason},
                )
            except ValueError as exc:
                raise ToolError(str(exc)) from exc

        return {
            "note": await run_db_async(apply),
            "message": "Agents receive this note on their next connection.",
        }
