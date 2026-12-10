"""Carry persisted flow and subject references across an MCP server edit."""

from copy import deepcopy
from typing import Any
from uuid import UUID

from sqlalchemy import select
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
    entry: Any,
    names: dict[str, str],
    routed_names: dict[str, str],
    old_server: str,
    new_server: str,
) -> Any:
    """Retain the allowlist entry shape used by its client."""
    if isinstance(entry, str):
        return routed_names.get(entry, entry)
    if not isinstance(entry, dict):
        return entry
    owner = entry.get("server_name") or DEFAULT_TOOL_SERVER
    if owner not in (old_server, DEFAULT_TOOL_SERVER):
        return entry
    updated = dict(entry)
    key = "tool_name" if "tool_name" in entry else "name"
    mapping = routed_names if owner == DEFAULT_TOOL_SERVER else names
    if entry.get(key) in mapping:
        updated[key] = mapping[entry[key]]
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
    from preloop.models.crud import crud_mcp_tool
    from preloop.plugins.account_hooks import (
        VISIBLE_MCP_SERVER,
        extra_visible_ids,
        get_visibility_provider,
    )

    names: dict[str, str] = {}
    if (server.tool_prefix or "") != (new_prefix or ""):
        names = {
            exposed_tool_name(server.tool_prefix, tool.name): exposed_tool_name(
                new_prefix, tool.name
            )
            for tool in crud_mcp_tool.get_by_server(db, server_id=server.id)
        }
    accounts = {server.account_id}
    if get_visibility_provider() is not None:
        # The visibility hook answers in the consumer direction. Only accounts
        # with flow or subject settings can have a named reference to rewrite.
        candidates = select(models.Flow.account_id).union(
            select(models.Account.id).where(
                models.Account.meta_data[SUBJECT_GOVERNANCE_KEY]
                .as_string()
                .is_not(None)
            )
        )
        for account_id in db.scalars(candidates):
            if account_id != server.account_id and str(server.id) in {
                str(shared_id)
                for shared_id in extra_visible_ids(db, account_id, VISIBLE_MCP_SERVER)
            }:
                accounts.add(account_id)
    for account_id in sorted(accounts):
        _rename_account_references(db, server, account_id, new_name, names)


def _rename_account_references(
    db: Session,
    server: models.MCPServer,
    account_id: UUID,
    new_name: str,
    names: dict[str, str],
) -> None:
    """Rewrite references in one account that owns or shares the server."""
    from preloop.models.crud import crud_account, crud_mcp_server, crud_mcp_tool

    old_name = server.name
    conflicts: set[str] = set()
    account = crud_account.lock_for_update(db, account_id=account_id) if names else None
    visible = crud_mcp_server.get_active_visible_by_account(
        db, account_id=str(account_id)
    )
    others = {other.id: other for other in visible if other.id != server.id}
    routed_names = names
    server_name_conflicts = {other.name for other in others.values()} & {
        old_name,
        new_name,
    }
    if account is not None:
        # Flow and subject settings can contain only a published name. If a
        # destination also belongs to another route, never transfer that grant.
        # Visibility is ordered like call resolution: owned servers first,
        # then shared servers, oldest first within each group. A duplicate
        # behind this server does not own the old name in this account.
        preceding = set()
        for candidate in visible:
            if candidate.id == server.id:
                break
            preceding.add(candidate.id)
        occupied = set()
        earlier_names = set()
        for tool in crud_mcp_tool.get_by_visible_servers_for_account(
            db, account_id=str(account_id), server_ids=list(others)
        ):
            name = exposed_tool_name(others[tool.mcp_server_id].tool_prefix, tool.name)
            occupied.add(name)
            if tool.mcp_server_id in preceding:
                earlier_names.add(name)
        routed_names = {
            old: new for old, new in names.items() if old not in earlier_names
        }
        for old, new in names.items():
            if new in occupied:
                conflicts.add(new)
                if old in routed_names:
                    conflicts.add(old)
        metadata = account.meta_data or {}
        rewritten = _rename_subjects(metadata, routed_names, conflicts)
        if rewritten != metadata:
            crud_account.save_metadata(db, account=account, meta_data=rewritten)
    flows = (
        db.query(models.Flow)
        .options(
            load_only(models.Flow.allowed_mcp_tools, models.Flow.allowed_mcp_servers)
        )
        .filter_by(account_id=account_id)
        .order_by(models.Flow.id)
        .with_for_update(of=models.Flow)
        .populate_existing()
    )
    for flow in flows:
        if old_name != new_name and server_name_conflicts.intersection(
            flow.allowed_mcp_servers or []
        ):
            raise MCPReferenceConflictError("A flow has an ambiguous MCP server name")
        for entry in flow.allowed_mcp_tools or []:
            reference = _normalize_tool_entry(entry)
            if reference and reference[0] in server_name_conflicts:
                if old_name != new_name or reference[1] in names:
                    raise MCPReferenceConflictError(
                        "A flow has an ambiguous MCP server name"
                    )
            if (
                reference
                and reference[0] in (old_name, DEFAULT_TOOL_SERVER)
                and reference[1] in conflicts
            ):
                raise MCPReferenceConflictError(
                    "A flow would refer to a different MCP tool"
                )
        tools = [
            _rename_entry(entry, names, routed_names, old_name, new_name)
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
