"""Authenticated controls outside the two-tool MCP Code Mode surface."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import mcp_code_reads
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.services.dynamic_fastmcp import create_user_context_from_scope
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_code_trace import (
    ExecutionStatus,
    TraceUnavailableError,
    status,
)
from preloop.services.mcp_http import PreloopBearerAuthBackend

router = APIRouter(prefix="/mcp", tags=["MCP Code Mode"])
router.include_router(mcp_code_reads.router)


async def _caller(request: Request) -> UserContext:
    """Authenticate exactly as the dynamic MCP HTTP transport does."""
    credentials = await PreloopBearerAuthBackend().authenticate(request)
    if credentials:
        caller = await run_db_off_loop(
            lambda: create_user_context_from_scope({"user": credentials[1]})
        )
        if caller is not None:
            return caller
    raise HTTPException(
        401, "Authentication required", headers={"WWW-Authenticate": "Bearer"}
    )


async def _control(
    caller: UserContext, execution_id: UUID, response: Response, *, cancel: bool
) -> ExecutionStatus:
    try:
        result = await status(caller, execution_id, cancel=cancel)
    except TraceUnavailableError:
        raise HTTPException(503, "Execution status unavailable") from None
    if result is None:
        raise HTTPException(404, "Execution not found")
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/executions/availability")
async def availability(caller: UserContext = Depends(_caller)) -> dict[str, bool]:
    """Restrict the setup option to accounts configured for the runtime."""
    from preloop.services.mcp_code_flows import enabled as flows_enabled
    from preloop.services.mcp_code_gateway import available, effective_routes

    enabled = bool(await effective_routes(caller.account_id)) and await run_db_off_loop(
        available
    )
    return {"enabled": enabled, "flows": enabled and flows_enabled()}


@router.get("/executions/{execution_id}")
async def get_execution(
    execution_id: UUID, response: Response, caller: UserContext = Depends(_caller)
) -> ExecutionStatus:
    """Read the caller's redacted timeline."""
    return await _control(caller, execution_id, response, cancel=False)


@router.post("/executions/{execution_id}/cancel")
async def cancel_execution(
    execution_id: UUID, response: Response, caller: UserContext = Depends(_caller)
) -> ExecutionStatus:
    """Block subsequent dispatch. Already claimed calls can still complete."""
    return await _control(caller, execution_id, response, cancel=True)


class Decision(BaseModel, strict=True, extra="forbid"):
    """Vote on the exact proposal currently shown in the console."""

    digest: str = Field(min_length=1, max_length=128)
    approve: bool


@router.post("/executions/{execution_id}/decision")
async def decide_execution(
    execution_id: UUID,
    decision: Decision,
    response: Response,
    authorization: str = Header(default=""),
    user: models.User = Depends(get_current_active_user),
) -> ExecutionStatus:
    """Only a signed-in human owner can release or reject the frozen calls."""
    from preloop.services.builtin_conversation import human
    from preloop.services.mcp_code_trace import TraceConflictError, decide

    human(user, authorization)
    caller = UserContext(str(user.id), str(user.account_id), user.username)
    response.headers["Cache-Control"] = "no-store"
    try:
        result = await decide(caller, execution_id, decision.digest, decision.approve)
    except TraceConflictError:
        raise HTTPException(
            409, "Review changed or expired. Refresh the execution."
        ) from None
    except TraceUnavailableError:
        raise HTTPException(503, "Review unavailable") from None
    if result is None:
        raise HTTPException(404, "Review unavailable")
    return result
