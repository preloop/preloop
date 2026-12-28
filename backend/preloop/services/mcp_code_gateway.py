"""Opt-in MCP Code Mode. The gateway owns all authority and receipts."""

from __future__ import annotations

import asyncio
import json
import os
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from fastmcp.tools import Tool, ToolResult
from pydantic import ValidationError

from preloop.services import mcp_code_worker as worker
from preloop.services.mcp_code_catalog import (
    CodeEntry,
    CodeSearch,
    normalize_code_result,
)
from preloop.services.mcp_code_contract import CodeExecute

if TYPE_CHECKING:
    from preloop.services.dynamic_fastmcp import DynamicFastMCP
    from preloop.services.dynamic_mcp_server import UserContext

read_only_call: ContextVar[asyncio.Event | None] = ContextVar(
    "mcp_read_only_script", default=None
)


def refuse_script() -> bool:
    """Propagate a trusted denial even when a tool returns plain text."""
    signal = read_only_call.get()
    if signal is None:
        return False
    signal.set()
    return True


_BUILTINS = frozenset({"get_issue", "get_pull_request"})
_LIMITS = {"calls": 16, "wall_seconds": 15, "result_bytes": 65536}


def available() -> bool:
    """Probe only on deployments with an explicit read allowlist."""
    return bool(os.getenv("PRELOOP_CODE_READS")) and worker.worker_available()


def reads(account: str) -> dict[tuple[str | None, str], str]:
    """Resolve the operator-reviewed set of mutually shareable reads per tenant."""
    try:
        scopes = json.loads(os.getenv("PRELOOP_CODE_READS", "{}"))
        servers = scopes.get(str(account)) if isinstance(scopes, dict) else None
        if not isinstance(servers, dict):
            return {}
        effects = {}
        for server, names in servers.items():
            if not isinstance(names, list) or not server:
                return {}
            for name in names:
                if not isinstance(name, str) or not name:
                    return {}
                if server == "builtin":
                    if name not in _BUILTINS:
                        return {}
                    effects[(None, name)] = "read"
                else:
                    effects[(server, name)] = "read"
        return effects
    except (ValueError, RecursionError):
        return {}


def wrappers() -> list[Tool]:
    """Expose just the v1 protocol, without registering aliases globally."""
    return [
        Tool(name=name, description=model.__doc__, parameters=model.model_json_schema())
        for name, model in (("search", CodeSearch), ("execute", CodeExecute))
    ]


def _error(code: str) -> ToolResult:
    return ToolResult(content=code, is_error=True)


async def handle(
    gateway: DynamicFastMCP, caller: UserContext, name: str, arguments: dict[str, Any]
) -> ToolResult:
    """Parse only the two public tools. Never log validation input or source."""
    if not gateway._api_key_scope_allowed(
        "mcp:read"
    ) or not gateway._api_key_scope_allowed("mcp:write"):
        return _error("denied")
    try:
        effects = reads(caller.account_id)
        if not effects or not await asyncio.to_thread(available):
            return _error("unavailable")
        if await gateway._halt_dispatch_denial(caller.account_id):
            return _error("denied")
        if name == "search":
            search = CodeSearch.model_validate(arguments)
            catalog = await gateway._code_catalog(effects)
            return await asyncio.to_thread(catalog.search, search)
        if name != "execute":
            return _error("invalid_input")
        request = CodeExecute.model_validate(arguments)
    except ValidationError:
        return _error("invalid_input")
    except Exception:
        return _error("unavailable")
    return await execute(gateway, caller, request)


async def execute(
    gateway: DynamicFastMCP, caller: UserContext, request: CodeExecute
) -> ToolResult:
    """Admit one worker and reauthorize each resolved operation independently."""
    from preloop.services import mcp_code_trace as traces

    from preloop.services.dynamic_fastmcp_http import fresh_code_caller

    try:
        trace = await traces.begin(caller, request.source, _LIMITS, request.request_id)
    except traces.TraceUnavailableError:
        return _error("unavailable")
    usage = {"calls": 0}
    error = None
    result = None

    async def call(tool_id: str, args: dict[str, Any]) -> object:
        async with fresh_code_caller(caller):
            return await dispatch(tool_id, args)

    async def dispatch(tool_id: str, args: dict[str, Any]) -> object:
        effects = reads(caller.account_id)
        catalog = await gateway._code_catalog(effects)
        entry: CodeEntry | None = catalog.resolve(tool_id)
        child = await trace.claim(entry)
        usage["calls"] += 1
        failure = "tool_failed"
        try:
            if not entry or usage["calls"] > _LIMITS["calls"]:
                failure = "denied"
                raise PermissionError
            # Keep per-call context variables isolated. The worker serializes
            # broker operations, even when the script uses Promise.all.
            refused = asyncio.Event()
            token = read_only_call.set(refused)
            try:
                reply = await asyncio.create_task(
                    gateway.call_tool(
                        entry.public_name, args, _code_child=(entry, child)
                    )
                )
            finally:
                read_only_call.reset(token)
            if refused.is_set():
                raise PermissionError
            value = normalize_code_result(reply)
            failure = None
            return value
        except PermissionError:
            failure = "denied"
            raise
        finally:
            await trace.record(child, failure, audit_id=child if entry else None)

    try:
        result = await worker.run_code(
            request.source, call, tenant=str(caller.account_id)
        )
        if await trace.cancelled():
            error = "cancelled"
    except traces.TraceCancelledError:
        error = "cancelled"
    except PermissionError:
        error = "denied"
    except traces.TraceUnavailableError:
        error = "unavailable"
    except worker.CodeWorkerError as exc:
        error = {
            "worker_timeout": "timeout",
            "worker_unavailable": "unavailable",
            "worker_busy": "unavailable",
            "call_limit": "limit_exceeded",
            "result_limit": "limit_exceeded",
            "invalid_source": "invalid_input",
            "script_error": "invalid_input",
            "invalid_call": "invalid_input",
        }.get(exc.code, "tool_failed")
    except asyncio.CancelledError:
        await asyncio.shield(trace.finish("cancelled", usage))
        raise
    except Exception:
        error = "tool_failed"
    try:
        state = await trace.finish(error, usage)
    except traces.TraceUnavailableError:
        return _error("unavailable")
    if state == "cancelled":
        error = "cancelled"
    path = f"/api/v1/mcp/executions/{trace.execution_id}"
    payload = {
        "execution_id": trace.execution_id,
        "state": state,
        "usage": usage,
        "truncated": False,
        "links": {
            "status": path,
            "cancel": path + "/cancel",
            "console": f"/console/code-executions/{trace.execution_id}",
        },
        **({"error": error} if error else {"result": result}),
    }
    return ToolResult(
        content=json.dumps(payload), structured_content=payload, is_error=bool(error)
    )
