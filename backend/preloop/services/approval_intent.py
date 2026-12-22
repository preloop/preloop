"""Resolve the same justification mode for discovery and dispatch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.policy.defaults import POLICY_DEFAULTS_META_KEY, parse_defaults
from preloop.services.sensitive_data.policy_store import parse_sensitive_data_config
from preloop.services.sensitive_data.tool_policy import applicable_rules
from preloop.services.subject_governance import (
    _tool_enabled_override_names,
    get_account_governance_defaults,
    get_scoped_tool_rules,
    oauth_subject,
)

if TYPE_CHECKING:
    from preloop.services.dynamic_mcp_server import UserContext


def justification_modes(
    db: Session,
    context: UserContext,
    meta: dict[str, Any],
    configs: Iterable[models.ToolConfiguration],
    builtins: Iterable[str],
    proxies: Iterable[tuple[str, UUID, str, str]],
) -> dict[tuple[bool, str], str]:
    """Resolve visible tool modes without evaluating hypothetical arguments.

    Args:
        db: Caller-owned session.
        context: Authenticated caller and intersected tool sets.
        meta: Account governance metadata.
        configs: Account rows followed by the caller's own agent rows.
        builtins: Visible builtin names.
        proxies: Exposed name, server id, upstream name and server label.

    Returns:
        Active modes keyed by builtin status and exposed name.
    """
    default = get_account_governance_defaults(meta).get("justification_mode")
    inherit = default in ("optional", "required")
    routes: dict[tuple[bool, str], tuple[UUID | None, str, str]] = {
        (True, name): (None, name, "preloop-mcp") for name in builtins
    }
    routes.update(
        {(False, name): (sid, tool, label) for name, sid, tool, label in proxies}
    )
    configs = list(configs)
    # Only routes that a row names can match one. Text ids for every tool of a
    # large account would cost more than the rest of this function.
    named = {
        upstream
        for config in configs
        if isinstance(upstream := getattr(config, "upstream_name", None), str)
    }
    identities = {
        (str(sid), tool): key
        for key, (sid, tool, _) in routes.items()
        if sid and tool in named
    }
    overrides: dict[tuple[bool, str], str] = {}
    held: set[tuple[bool, str]] = set()
    rules = (
        crud.crud_tool_access_rule.approval_config_ids(
            db, account_id=context.account_id
        )
        if inherit
        else set()
    )
    for config in configs:
        builtin = config.tool_source == "builtin"
        upstream_name = getattr(config, "upstream_name", None)
        if builtin:
            keys = [
                (True, alias)
                for alias in _tool_enabled_override_names(config.tool_name)
            ]
        elif config.tool_source != "mcp":
            continue
        elif server_id := getattr(config, "mcp_server_id", None):
            if isinstance(upstream_name, str) and upstream_name:
                route_key = identities.get((str(server_id), upstream_name))
                keys = [route_key] if route_key else []
            else:
                # A legacy row still belongs to exactly one server.
                route = routes.get((False, config.tool_name))
                if not route or str(route[0]) != str(server_id):
                    continue
                keys = [(False, config.tool_name)]
        else:
            keys = [(False, config.tool_name)]
        for key in keys:
            mode = config.justification_mode
            if isinstance(mode, str) and mode in ("optional", "required", "off"):
                if overrides.get(key) != "required" or config.managed_agent_id:
                    overrides[key] = mode
            if inherit and (config.approval_workflow_id or config.id in rules):
                held.add(key)

    if inherit and isinstance(default, str):
        policy = parse_defaults(meta.get(POLICY_DEFAULTS_META_KEY))
        sensitive = parse_sensitive_data_config(meta.get("sensitive_data"), strict=True)
        for key, (server, upstream, label) in routes.items():
            builtin, name = key
            if key in overrides:
                continue
            subject: dict[str, str | None] = {
                **oauth_subject(context),
                "api_key_id": context.api_key_id,
                "flow_id": context.flow_id,
                "managed_agent_id": context.managed_agent_id,
                "tool_source": "builtin" if builtin else "mcp",
            }
            surface = context.tool_surface
            if (
                key in held
                or (
                    not builtin
                    and (
                        policy.unknown_tools == "require_approval"
                        or policy.require_approval_for_new_tools
                    )
                )
                or (
                    surface
                    and surface.decision(server, upstream)[0] == "require_approval"
                )
                or any(
                    rule.get("is_enabled", True)
                    and rule.get("action") == "require_approval"
                    for alias in (
                        _tool_enabled_override_names(name) if builtin else (name,)
                    )
                    for rule in get_scoped_tool_rules(
                        meta, tool_name=alias, subject_context=subject
                    )
                )
                or any(
                    rule.action == "require_approval"
                    for target in ("tool.args", "tool.result")
                    for rule in applicable_rules(
                        sensitive,
                        target,
                        tool_name=name,
                        server_name=label,
                        managed_agent_id=context.managed_agent_id,
                    )
                )
            ):
                overrides[key] = default
    return {key: mode for key, mode in overrides.items() if mode != "off"}
