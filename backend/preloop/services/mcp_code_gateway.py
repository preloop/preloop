"""Opt-in MCP Code Mode. The gateway owns all authority and receipts."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastmcp.tools import Tool, ToolResult
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.services import mcp_code_pins as pins
from preloop.services import mcp_code_reads as reads
from preloop.services import mcp_code_worker as worker
from preloop.services.db_executor import run_db_async
from preloop.services.mcp_code_catalog import (
    CodeEntry,
    CodeSearch,
    normalize_code_result,
)
from preloop.services.mcp_code_contract import EXAMPLE, CodeExecute
from preloop.services.mcp_code_policy import CodePolicy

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


_live: set[asyncio.Task[ToolResult]] = set()


def _finished(task: asyncio.Task[ToolResult]) -> None:
    _live.discard(task)
    if not task.cancelled():
        task.exception()


_LIMITS = {
    "calls": worker.READ_CALLS,
    "wall_seconds": worker.READ_SECONDS,
    "parallel": worker.READ_WIDTH,
    "result_bytes": 65536,
}


def available() -> bool:
    """Probe the configured runtime independently of tenant authorization."""
    return worker.worker_available()


async def effective_routes(account: str) -> dict[tuple[str | None, str], str]:
    """Load current route eligibility off the event loop."""
    if reads.operator_managed():
        return routes(account)
    return await run_db_async(lambda db: routes(account, db))


def routes(
    account: str, db: Session | None = None
) -> dict[tuple[str | None, str], str]:
    """Operator maps replace the account selection entirely."""
    if worker.runtime() not in {"local", "docker"}:
        return {}
    try:
        if not reads.operator_managed():
            return (
                reads.account_routes(db, UUID(str(account))) if db is not None else {}
            )
        scopes = json.loads(os.getenv("PRELOOP_CODE_READS", "{}"))
        servers = scopes.get(str(account), {}) if isinstance(scopes, dict) else None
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
                    if name not in reads.BUILTINS:
                        return {}
                    effects[(None, name)] = "read"
                else:
                    effects[(server, name)] = "read"
        # Reviewed writes require an independently configured version argument.
        writes = json.loads(os.getenv("PRELOOP_CODE_WRITES", "{}"))
        if not isinstance(writes, dict):
            return {}
        account_writes = writes.get(str(account), {})
        if not isinstance(account_writes, dict):
            return {}
        for server, routes in account_writes.items():
            if str(UUID(server)) != server or not isinstance(routes, dict):
                return {}
            for name, field in routes.items():
                if (
                    not name
                    or not isinstance(field, str)
                    or not field.isidentifier()
                    or (server, name) in effects
                ):
                    return {}
                effects[(server, name)] = "versioned:" + field
        return effects
    except (ValueError, RecursionError):
        return {}


def wrappers() -> list[Tool]:
    """Expose just the v1 protocol, without registering aliases globally."""
    usage = (
        f"Example execute source: {EXAMPLE}. Replace ID with tools[].id from search "
        "and match inputSchema. Each call returns structured data directly, "
        "a string for single text, or an array of content blocks. Aggregate "
        "inside the script and return a small JSON value in the result field. "
        f"Read limits: {_LIMITS['calls']} calls in {_LIMITS['wall_seconds']} "
        "seconds per script, two active scripts per account per process. "
        f"Use Promise.all for up to {worker.READ_WIDTH} parallel reads at a time. "
        "Batch replies share one gateway frame. "
        "16 KiB normalized source, 64 KiB worker frames including the result, "
        "256 KiB gateway frames. Split larger tasks into batches."
    )
    return [
        Tool(
            name=name,
            description=f"{model.__doc__}\n{usage}",
            parameters=model.model_json_schema(),
        )
        for name, model in (("search", CodeSearch), ("execute", CodeExecute))
    ]


def _error(code: str) -> ToolResult:
    return ToolResult(content=code, is_error=True)


def _input_error(name: str, exc: ValidationError) -> ToolResult:
    """Explain the first invalid field without reflecting client keys or values."""
    issue = exc.errors(include_input=False, include_context=False)[0]
    field = issue["loc"][:1]
    if name == "search":
        hint = (
            'Use {"query":"issue"} with up to 512 characters, optional server '
            "(up to 256 characters), cursor from next_cursor and limit 1 to 10."
        )
    else:
        if issue["type"] == "extra_forbidden":
            reason = "Unexpected field. Supply only source, mode and request_id."
        elif field == ("source",):
            reason = "Supply JavaScript source (1 to 16384 UTF-8 bytes after wrapping)."
        elif field == ("mode",):
            reason = "Unknown mode. Use read, plan or interactive."
        elif field == ("request_id",):
            reason = "Use 1 to 128 letters, digits or ._:- for request_id."
        else:
            reason = "Plan and interactive require a fresh canonical UUIDv4 request_id."
        hint = f"{reason} Example source: {EXAMPLE}"
    payload = {"error": "invalid_input", "hint": hint}
    return ToolResult(
        content=json.dumps(payload), structured_content=payload, is_error=True
    )


async def handle(
    gateway: DynamicFastMCP, caller: UserContext, name: str, arguments: dict[str, Any]
) -> ToolResult:
    """Parse only the two public tools. Never log validation input or source."""
    if not gateway._api_key_scope_allowed(
        "mcp:read"
    ) or not gateway._api_key_scope_allowed("mcp:write"):
        return _error("denied")
    try:
        effects = await effective_routes(caller.account_id)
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
        request = await asyncio.to_thread(CodeExecute.model_validate, arguments)
    except ValidationError as exc:
        return _input_error(name, exc)
    except Exception:
        return _error("unavailable")
    if request.mode == "read":
        return await execute(gateway, caller, request)
    if not caller.user_id or not (caller.api_key_id or caller.oauth_client_id):
        return _error("denied")
    # Keep a bounded continuation alive on transport loss. The execution ID
    # is known to the client before dispatch. Explicit cancellation uses it.
    task = asyncio.create_task(execute(gateway, caller, request))
    _live.add(task)
    task.add_done_callback(_finished)
    return await asyncio.shield(task)


def withheld(execution_id: str) -> ToolResult:
    """Disclose no counts, outcomes, errors or timing for protected results."""
    path = f"/api/v1/mcp/executions/{execution_id}"
    envelope = {
        "execution_id": execution_id,
        "state": "withheld",
        "links": {"status": path, "cancel": path + "/cancel"},
    }
    return ToolResult(content=json.dumps(envelope), structured_content=envelope)


async def execute(
    gateway: DynamicFastMCP, caller: UserContext, request: CodeExecute
) -> ToolResult:
    """Admit one worker and reauthorize each resolved operation independently."""
    from preloop.services import mcp_code_trace as traces
    from preloop.services.dynamic_fastmcp_http import fresh_code_caller

    policy = CodePolicy(str(caller.account_id))
    reviewed = request.mode != "read"
    if reviewed and not any(
        v.startswith("versioned:")
        for v in (await effective_routes(caller.account_id)).values()
    ):
        return _error("denied")
    limits = (
        {"wall_seconds": 100, "calls": 32, "result_bytes": 65536}
        if reviewed
        else _LIMITS
    )
    try:
        trace = await traces.begin(
            caller,
            request.source,
            limits,
            request.request_id,
            mode=request.mode,
            policy_id=policy.policy_id,
            withhold=policy.strict or bool(policy.reason),
        )
    except traces.TraceCancelledError:
        return _error("cancelled")
    except traces.TraceConflictError:
        return _error("conflict")
    except traces.TraceUnavailableError:
        return _error("unavailable")
    if trace.duplicate is not None:
        if trace.duplicate.state == "withheld":
            return withheld(trace.execution_id)
        receipt = {
            "execution_id": trace.execution_id,
            "state": trace.duplicate.state,
            "usage": trace.duplicate.usage,
            "duplicate": True,
            "truncated": False,
            "links": {"status": f"/api/v1/mcp/executions/{trace.execution_id}"},
        }
        return ToolResult(content=json.dumps(receipt), structured_content=receipt)
    usage = {"calls": 0}
    error = None
    hint = None
    result = None

    admission = asyncio.Lock()

    async def call(tool_id: str, args: dict[str, Any]) -> object:
        # Keep reservations in script order. Only the governed dispatch may
        # overlap, each with a fresh identity and its own context variables.
        async with AsyncExitStack() as stack:
            async with admission:
                await stack.enter_async_context(fresh_code_caller(caller))
                effects = await effective_routes(caller.account_id)
                catalog = await gateway._code_catalog(effects)
                entry = catalog.resolve(tool_id)
                child = await trace.claim(entry)
                usage["calls"] += 1
                # A transfer budget can depend on the previous reply size.
                if policy.strict:
                    return await dispatch(entry, child, args)
            return await dispatch(entry, child, args)

    async def dispatch(
        entry: CodeEntry | None, child: str, args: dict[str, Any]
    ) -> object:
        failure = "tool_failed"
        try:
            if not entry or entry.effect != "read" or usage["calls"] > _LIMITS["calls"]:
                failure = "denied"
                raise PermissionError
            pins.verify(entry)
            value = await send(entry, args, child)
            failure = None
            return value
        except PermissionError:
            failure = "denied"
            raise
        finally:
            await trace.record(child, failure, audit_id=child if entry else None)

    async def send(entry: CodeEntry, args: dict[str, Any], child: str) -> object:
        # Keep each tool's policy context independent of the next one.
        policy.dispatch(entry, args, approved=reviewed and entry.effect == "write")
        refused = asyncio.Event()
        token = read_only_call.set(refused)
        binding = reads.live_read.set(
            (entry.upstream, entry.read_schema) if entry.read_schema else None
        )
        try:
            reply = await asyncio.create_task(
                gateway.call_tool(entry.public_name, args, _code_child=(entry, child))
            )
        finally:
            reads.live_read.reset(binding)
            read_only_call.reset(token)
        if refused.is_set():
            raise PermissionError
        value = normalize_code_result(reply)
        policy.receive(value)
        return value

    async def current(
        principal: UserContext, tool_id: str, args: dict[str, Any]
    ) -> CodeEntry:
        from jsonschema import Draft202012Validator
        from referencing import Registry

        entry = (
            await gateway._code_catalog(await effective_routes(caller.account_id))
        ).resolve(tool_id)
        if not entry or not entry.server_id:
            raise PermissionError
        pins.verify(entry)
        policy.check(entry, args)
        validator = Draft202012Validator(entry.tool.parameters, registry=Registry())
        if not await asyncio.to_thread(validator.is_valid, args):
            raise worker.CodeWorkerError("invalid_call")
        if entry.effect == "write":
            from preloop.services.mcp_code_preflight import preflight

            destinations: list[str] = []
            revision = await preflight(
                gateway, principal, entry, args, destinations=destinations
            )
            return replace(
                entry, identity_revision=revision, restorations=tuple(destinations)
            )
        return entry

    async def resolve(
        tool_id: str, args: dict[str, Any]
    ) -> tuple[CodeEntry, str | None]:
        async with fresh_code_caller(caller) as principal:
            entry = await current(principal, tool_id, args)
            return entry, entry.version_field

    async def apply_one(entry: CodeEntry, args: dict[str, Any], child: str) -> object:
        async with fresh_code_caller(caller) as principal:
            actual = await current(principal, entry.id, args)
            if (
                actual.identity_revision != entry.identity_revision
                or actual.restorations != entry.restorations
                or actual.describe() != entry.describe()
                or actual.server_id != entry.server_id
            ):
                raise PermissionError
            if await trace.cancelled():
                raise traces.TraceCancelledError
            if actual.effect != "write":
                return await send(actual, args, child)
            from preloop.services.mcp_code_outbound import bind_write

            if request.mode == "interactive" and not worker.continuation_alive():
                raise PermissionError
            with bind_write(actual, args) as guard:
                try:
                    value = await send(actual, args, child)
                except PermissionError:
                    if guard.dispatched:
                        raise worker.CodeWorkerError("result_withheld") from None
                    raise
                if not guard.dispatched:
                    raise PermissionError
                return value

    async def run_reviewed() -> object:
        from preloop.services.mcp_code_changes import Changes

        changes = Changes(trace, request.mode, resolve, apply_one, policy=policy)

        async def broker(tool_id: str, args: dict[str, Any]) -> object:
            if tool_id.startswith("propose:"):
                return await changes.propose(tool_id.removeprefix("propose:"), args)
            return await changes.call(tool_id, args)

        try:
            async with asyncio.timeout(100):
                output = await worker.run_code(
                    request.source,
                    broker,
                    tenant=str(caller.account_id),
                    apply=changes.apply,
                )
                return output
        finally:
            usage["calls"] = changes.calls

    try:
        required = pins.bindings(caller, request, limits)
        if required:
            async with fresh_code_caller(caller):
                catalog = await gateway._code_catalog(
                    await effective_routes(caller.account_id)
                )
                for tool_id in required:
                    pins.verify(catalog.resolve(tool_id))
        if reviewed:
            result = await run_reviewed()
        else:
            result = await worker.run_code(
                request.source, call, tenant=str(caller.account_id)
            )
        if await trace.cancelled():
            error = "cancelled"
        else:
            policy.output(result)
    except traces.TraceCancelledError:
        error = "cancelled"
    except PermissionError:
        error = "denied"
    except traces.TraceUnavailableError:
        error = "unavailable"
    except traces.TraceExpiredError:
        error = "expired"
    except TimeoutError:
        error = "timeout"
    except worker.CodeWorkerError as exc:
        error = {
            "worker_timeout": "timeout",
            "expired": "expired",
            "interactive_required": "interactive_required",
            "worker_unavailable": "unavailable",
            "worker_busy": "unavailable",
            "call_limit": "limit_exceeded",
            "result_limit": "limit_exceeded",
            "invalid_source": "invalid_input",
            "script_error": "invalid_input",
            "invalid_call": "invalid_input",
        }.get(exc.code, "tool_failed")
        hint = {
            "invalid_source": f"Use up to 16 KiB of JavaScript. Example: {EXAMPLE}",
            "script_error": (
                "Script failed or returned no JSON value. Check syntax, field "
                f"access and return a JSON value. Example: {EXAMPLE}"
            ),
            "invalid_call": (
                "Use the exact search ID and an argument object matching "
                f"inputSchema. Example: {EXAMPLE}"
            ),
            "call_limit": f"Split work into batches of at most {limits['calls']} calls.",
            "result_limit": "Frame too large. Aggregate in the script and return less data.",
            "worker_timeout": f"Reduce work to fit within {limits['wall_seconds']} seconds.",
        }.get(exc.code)
    except asyncio.CancelledError:
        if policy.strict or policy.reason:
            usage.update(policy.usage)
        await asyncio.shield(
            trace.finish(
                "cancelled",
                usage,
                policy_reason=policy.reason,
                model_allowed=policy.model_allowed(),
            )
        )
        raise
    except Exception:
        error = "tool_failed"
    try:
        if policy.strict or policy.reason:
            usage.update(policy.usage)
        state = await trace.finish(
            error,
            usage,
            policy_reason=policy.reason,
            model_allowed=policy.model_allowed(),
        )
        if reviewed:
            final = await traces.status(caller, UUID(trace.execution_id))
            if final:
                usage.update(final.usage)
    except traces.TraceUnavailableError:
        return _error("unavailable")
    if not policy.model_allowed():
        return withheld(trace.execution_id)
    if state in {"cancelled", "expired", "unknown"}:
        error = state
        hint = None
    path = f"/api/v1/mcp/executions/{trace.execution_id}"
    payload = {
        "execution_id": trace.execution_id,
        "state": state,
        **({"policy_reason": policy.reason} if policy.reason else {}),
        "usage": usage,
        "truncated": False,
        "links": {
            "status": path,
            "cancel": path + "/cancel",
            "console": f"/console/code-executions/{trace.execution_id}",
        },
        **({"hint": hint} if hint else {}),
        **({"error": error} if error else {"result": result}),
    }
    return ToolResult(
        content=json.dumps(payload), structured_content=payload, is_error=bool(error)
    )
