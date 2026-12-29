"""Simulate the normal proxy gates before showing a Code Mode write for review."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from uuid import UUID

from preloop.api.auth.key_scopes import mcp_scope_allowed
from preloop.api.loop_safety import run_db_off_loop
from preloop.models.db.session import get_async_db_session
from preloop.services import dynamic_fastmcp as dispatch
from preloop.services.mcp_code_catalog import CodeEntry, _token
from preloop.services.policy_evaluator import evaluate_policy_async
from preloop.utils.reserved_arguments import argument_name_error

if TYPE_CHECKING:
    from preloop.services.dynamic_fastmcp import DynamicFastMCP, GrantDispatchSnapshot
    from preloop.services.dynamic_mcp_server import UserContext


def identity_revision(snapshot: GrantDispatchSnapshot) -> str:
    """Bind the concrete owner, credentials, grant and route without exposing them."""
    return _token(
        "code-dispatch-v1",
        dispatch._member_inventory_key(snapshot),
        snapshot.tool_name,
        snapshot.upstream_name,
        snapshot.server_name,
    )


async def preflight(
    gateway: DynamicFastMCP,
    caller: UserContext,
    entry: CodeEntry,
    args: dict[str, Any],
    *,
    destinations: list[str] | None = None,
) -> str:
    """Check a freshly resolved proxy mutation. Dispatch still rechecks all gates.

    Returns:
        An opaque revision to freeze alongside the concrete arguments.

    Raises:
        PermissionError: Any denial, independent approval or unverifiable gate.
    """
    try:
        return await _check(gateway, caller, entry, args, destinations=destinations)
    except Exception:
        # Keep policy diagnostics, sign-in details and arguments out of the worker.
        raise PermissionError from None


async def _check(
    gateway: DynamicFastMCP,
    caller: UserContext,
    entry: CodeEntry,
    args: dict[str, Any],
    *,
    destinations: list[str] | None = None,
) -> str:
    route = (caller.mcp_proxied_tools or {}).get(entry.name)
    if (
        entry.effect != "write"
        or not entry.server_id
        or not entry.upstream
        or route is None
        or str(route.server.id) != entry.server_id
        or route.name != entry.upstream
        # The gateway consumes this field. Do not lose a real upstream argument.
        or "justification" in route.input_schema.get("properties", {})
        or entry.version_field == "justification"
        or not mcp_scope_allowed(caller.api_key_scopes, "mcp:read")
        or not mcp_scope_allowed(caller.api_key_scopes, "mcp:write")
        or caller.tool_set_unavailable
        or argument_name_error(args)
        or await gateway._halt_dispatch_denial(caller.account_id)
    ):
        raise PermissionError

    arguments = dict(args)
    reason = arguments.pop("justification", None)
    if dispatch._stale_schema_error(entry.name, arguments, [entry.tool], entry.server):
        raise PermissionError
    snapshot, _ = await dispatch._prepare_grant_dispatch(
        caller.account_id,
        entry.name,
        caller=caller,
        introspect=False,
        check_justification=not (isinstance(reason, str) and reason.strip()),
    )
    if (
        snapshot is None
        or snapshot.account_id != caller.account_id
        or snapshot.tool_name != entry.name
        or snapshot.client_config["server_id"] != entry.server_id
        or snapshot.upstream_name != entry.upstream
        or snapshot.server_name != entry.server
        or await gateway._restricted_runtime_denial(caller, snapshot)
    ):
        raise PermissionError

    config, detectors = await asyncio.to_thread(
        dispatch._load_sensitive_data_policy, caller.account_id
    )
    checked, restoration = await asyncio.to_thread(
        dispatch._check_placeholders,
        arguments,
        caller,
        config,
        snapshot,
        route.input_schema,
    )
    if restoration:
        if destinations is None:
            raise PermissionError
        destinations.extend(restoration.destinations)
    server_id = UUID(entry.server_id)
    if caller.tool_surface is not None:
        action, _, _ = await asyncio.to_thread(
            caller.tool_surface.decision, server_id, entry.upstream, checked
        )
        if action != "allow":
            raise PermissionError

    grant = await dispatch._evaluate_snapshot_grant(snapshot, force=True)
    if grant is not None and grant.deny_reason:
        raise PermissionError
    bindings = await _sensitive_bindings(caller, entry, arguments, config, detectors)
    if restoration:
        bindings = await _sensitive_bindings(
            caller, entry, checked, config, detectors, restoration.types
        )
    if grant is not None:
        bindings["grant"] = grant.binding

    async with get_async_db_session() as db:
        action, workflow, _ = await evaluate_policy_async(
            db=db,
            record=False,
            record_denials=False,
            tool_name=entry.name,
            tool_args=arguments,
            condition_arguments=checked if restoration else None,
            account_id=UUID(caller.account_id),
            user_id=UUID(caller.user_id) if caller.user_id else None,
            server_name=snapshot.server_name,
            execution_id=UUID(caller.flow_execution_id)
            if caller.flow_execution_id
            else None,
            tool_source="mcp",
            mcp_server_id=server_id,
            upstream_name=snapshot.upstream_name,
            extra_bindings=bindings or None,
            subject_context={
                "upstream_identity": snapshot.identity,
                "api_key_id": caller.api_key_id,
                "flow_id": caller.flow_id,
                "managed_agent_id": caller.managed_agent_id,
                "runtime_session_id": caller.runtime_session_id,
                "runtime_principal_type": caller.runtime_principal_type,
                "runtime_principal_id": caller.runtime_principal_id,
                "runtime_principal_name": caller.runtime_principal_name,
            },
        )
    if action != "allow" or workflow is not None:
        raise PermissionError
    owner = await run_db_off_loop(
        lambda: dispatch._shared_tool_ceiling(
            caller.account_id,
            entry.name,
            checked,
            caller.managed_agent_id,
            is_proxied=True,
        )
    )
    if owner != "allow":
        raise PermissionError
    return identity_revision(snapshot)


async def _sensitive_bindings(
    caller: UserContext,
    entry: CodeEntry,
    arguments: dict[str, Any],
    config: Any,
    detectors: Any,
    restored: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Never put policy-redacted arguments into a plaintext review."""
    if config is None:
        return {}
    outcome = await asyncio.to_thread(
        dispatch._evaluate_sensitive_tool_target,
        config=config,
        detector_config=detectors,
        target="tool.args",
        payload=arguments,
        tool_name=entry.name,
        server_name=entry.server,
        managed_agent_id=caller.managed_agent_id,
        runtime_session_id=caller.runtime_session_id,
        account_id=caller.account_id,
        user_id=caller.user_id,
        record=False,
        presence_types=restored,
    )
    if restored:
        if outcome.action in {"deny", "require_approval"} or (
            outcome.scan and outcome.scan.timed_out
        ):
            raise PermissionError
    elif outcome.action not in {"allow", "notify"} or outcome.redactions:
        raise PermissionError
    return outcome.bindings() if outcome.scan is not None else {}
