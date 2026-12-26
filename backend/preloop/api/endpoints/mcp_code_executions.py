"""Authenticated controls outside the two-tool MCP Code Mode surface."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from preloop.api.loop_safety import run_db_off_loop
from preloop.services.dynamic_fastmcp import create_user_context_from_scope
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_code_trace import (
    ExecutionStatus,
    TraceUnavailableError,
    status,
)
from preloop.services.mcp_http import PreloopBearerAuthBackend

router = APIRouter(prefix="/mcp/executions", tags=["MCP Code Mode"])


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


@router.get("/availability")
def availability(caller: UserContext = Depends(_caller)) -> dict[str, bool]:
    """Restrict the setup option to accounts configured for the runtime."""
    from preloop.services.mcp_code_gateway import available, reads

    return {"enabled": bool(reads(caller.account_id)) and available()}


@router.get("/{execution_id}")
async def get_execution(
    execution_id: UUID, response: Response, caller: UserContext = Depends(_caller)
) -> ExecutionStatus:
    """Read the caller's redacted timeline."""
    return await _control(caller, execution_id, response, cancel=False)


@router.post("/{execution_id}/cancel")
async def cancel_execution(
    execution_id: UUID, response: Response, caller: UserContext = Depends(_caller)
) -> ExecutionStatus:
    """Block subsequent dispatch. Already claimed calls can still complete."""
    return await _control(caller, execution_id, response, cancel=True)
