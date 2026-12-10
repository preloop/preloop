"""Carry persisted flow and subject references across an MCP server edit."""

from copy import deepcopy
from typing import Any

from sqlalchemy.orm import Session, load_only

from preloop.models import models
from preloop.services.mcp_config_service import (
    DEFAULT_TOOL_SERVER,
    _normalize_tool_entry,
)
from preloop.services.mcp_tool_collisions import exposed_tool_name
from preloop.services.subject_governance import SUBJECT_GOVERNANCE_KEY, SUBJECT_TYPES


class MCPReferenceConflictError(ValueError):
    """Two named subject policies would occupy the same tool entry."""


def _rename_entry(
    entry: Any, names: dict[str, str], old_server: str, new_server: str
) -> Any:
    """Retain the allowlist entry shape used by its client."""
    if isinstance(entry, str):
        return names.get(entry, entry)
    if not isinstance(entry, dict):
        return entry
    owner = entry.get("server_name") or DEFAULT_TOOL_SERVER
    if owner not in (old_server, DEFAULT_TOOL_SERVER):
        return entry
    updated = dict(entry)
    key = "tool_name" if "tool_name" in entry else "name"
    if entry.get(key) in names:
        updated[key] = names[entry[key]]
    if owner == old_server and "server_name" in entry:
        updated["server_name"] = new_server
    return updated


def _rename_subjects(meta: dict, names: dict[str, str], conflicts: set[str]) -> dict:
    """Move MCP rules and enablement together, preserving native-source rules."""
    updated = deepcopy(meta)
    governance = updated.get(SUBJECT_GOVERNANCE_KEY) or {}
    for subject_type in SUBJECT_TYPES:
        for subject in (governance.get(subject_type) or {}).values():
            rules = subject.get("tool_rules", {})
            for name in conflicts.intersection(rules):
                if any(rule.get("source") in ("mcp", "", None) for rule in rules[name]):
                    raise MCPReferenceConflictError(
                        "A subject rule would refer to a different MCP tool"
                    )
            if conflicts.intersection(subject.get("tool_enabled_overrides", {})):
                raise MCPReferenceConflictError(
                    "A subject override would refer to a different MCP tool"
                )
            rewritten = {}
            for name, entries in rules.items():
                target = names.get(name, name)
                if name == target:
                    rewritten.setdefault(name, []).extend(entries)
                    continue
                moved = [
                    rule for rule in entries if rule.get("source") in ("mcp", "", None)
                ]
                retained = [
                    rule
                    for rule in entries
                    if rule.get("source") not in ("mcp", "", None)
                ]
                if retained:
                    rewritten.setdefault(name, []).extend(retained)
                if moved or not entries:
                    if target in rules and target not in names:
                        raise MCPReferenceConflictError(
                            "A subject already has rules at the new tool name"
                        )
                    rewritten.setdefault(target, []).extend(moved)
            if rules:
                subject["tool_rules"] = rewritten
            overrides = subject.get("tool_enabled_overrides", {})
            if overrides:
                renamed = {
                    names.get(key, key): value for key, value in overrides.items()
                }
                if len(renamed) != len(overrides):
                    raise MCPReferenceConflictError(
                        "Conflicting tool enablement at the new name"
                    )
                subject["tool_enabled_overrides"] = renamed
    return updated


def rename_references(
    db: Session,
    server: models.MCPServer,
    new_name: str,
    new_prefix: str | None,
) -> None:
    """Update references to this server under the caller's server row lock."""
    from preloop.models.crud import crud_account, crud_mcp_server, crud_mcp_tool

    old_name = server.name
    names: dict[str, str] = {}
    conflicts: set[str] = set()
    if server.tool_prefix != new_prefix:
        names = {
            exposed_tool_name(server.tool_prefix, tool.name): exposed_tool_name(
                new_prefix, tool.name
            )
            for tool in crud_mcp_tool.get_by_server(db, server_id=server.id)
            if not tool.shadowed
        }
        account = crud_account.lock_for_update(db, account_id=server.account_id)
        # Flow and subject settings can contain only a published name. If a
        # destination also belongs to another route, never transfer that grant.
        others = {
            s.id: s
            for s in crud_mcp_server.get_active_visible_by_account(
                db, account_id=str(server.account_id)
            )
            if s.id != server.id
        }
        occupied = {
            exposed_tool_name(others[t.mcp_server_id].tool_prefix, t.name)
            for t in crud_mcp_tool.get_by_visible_servers_for_account(
                db, account_id=str(server.account_id), server_ids=list(others)
            )
        }
        for old, new in names.items():
            if new in occupied:
                conflicts.update((old, new))
        metadata = account.meta_data or {}
        rewritten = _rename_subjects(metadata, names, conflicts)
        if rewritten != metadata:
            crud_account.save_metadata(db, account=account, meta_data=rewritten)
    flows = (
        db.query(models.Flow)
        .options(
            load_only(models.Flow.allowed_mcp_tools, models.Flow.allowed_mcp_servers)
        )
        .filter_by(account_id=server.account_id)
        .order_by(models.Flow.id)
        .with_for_update(of=models.Flow)
        .populate_existing()
    )
    for flow in flows:
        for entry in flow.allowed_mcp_tools or []:
            reference = _normalize_tool_entry(entry)
            if (
                reference
                and reference[0] in (old_name, DEFAULT_TOOL_SERVER)
                and reference[1] in conflicts
            ):
                raise MCPReferenceConflictError(
                    "A flow would refer to a different MCP tool"
                )
        tools = [
            _rename_entry(entry, names, old_name, new_name)
            for entry in flow.allowed_mcp_tools or []
        ]
        if tools != flow.allowed_mcp_tools:
            flow.allowed_mcp_tools = tools
        servers = [
            new_name if name == old_name else name
            for name in flow.allowed_mcp_servers or []
        ]
        if servers != flow.allowed_mcp_servers:
            flow.allowed_mcp_servers = servers
