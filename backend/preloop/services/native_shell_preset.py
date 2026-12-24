"""Starter rules for destructive native shell commands."""

import json
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_account_halt,
    crud_approval_workflow,
    crud_tool_access_rule,
)
from preloop.models.crud.tool_configuration import get_or_create_tool_configuration_sync
from preloop.services.mcp_catalog import CatalogStarterRule
from preloop.tools.native_defs import CODEX_EXEC_TOOLS

SHELL_TOOLS = ("Bash", "shell", "Shell", *CODEX_EXEC_TOOLS)

# Start at a shell command boundary and accept simple quoted words and sudo.
# This intentionally uses text matching. Shell strings and expansions cannot
# always be interpreted from a hook payload, and we never execute the examples.
_BOUNDARY = r"(^|[;&|\n])\s*(sudo\s+)?"
_END = r"(['\"]?)(\s|[;&|]|$)"
_ARG = r"[^;&|\n]*?"


class ShellExample(BaseModel):
    """Expected result of applying one starter rule to a shell command."""

    command: str
    matches: bool


class ShellStarterRule(CatalogStarterRule):
    """A shell starter rule with examples shown during installation."""

    checked_against: list[ShellExample]


class NativeShellPreset(BaseModel):
    """Installed together across the supported native shell tools."""

    name: str
    description: str
    rules: list[ShellStarterRule]


def _rule(key: str, label: str, pattern: str, yes: str, no: str) -> ShellStarterRule:
    """Build a catalog rule that uses the normal CEL tool rule evaluator."""
    return ShellStarterRule(
        id=key,
        label=label,
        tool="Shell",
        action="require_approval",
        condition=f"args.command.matches({json.dumps(_BOUNDARY + pattern)})",
        checked_against=[
            ShellExample(command=yes, matches=True),
            ShellExample(command=no, matches=False),
        ],
    )


DESTRUCTIVE_SHELL_PRESET = NativeShellPreset(
    name="Destructive shell commands need approval",
    description=(
        "Add rules for Claude Code, Codex CLI, and Cursor. Pattern rules on "
        "shell text are a safety net. They cannot enforce a security boundary."
    ),
    rules=[
        _rule(
            "discard-git-work",
            "Discard uncommitted Git work",
            r"""['"]?git['"]?\s+['"]?(restore|reset['"]?\s+--hard|checkout['"]?\s+--|clean['"]?\s+-([a-z]*f[a-z]*d|[a-z]*d[a-z]*f)[a-z]*|stash['"]?\s+(drop|clear))"""
            + _END,
            "git status && git 'restore' 'notes draft.md'",
            "git checkout feature/example",
        ),
        _rule(
            "force-push",
            "Force-push Git history",
            r"git\s+push\s+"
            + _ARG
            + r"""(['"]?--force(-with-lease|-if-includes)?|['"]?-[a-zA-Z]*f[a-zA-Z]*|\+)"""
            + r"([^\s;&|]*)",
            "git push --force-with-lease origin example",
            "git push origin example",
        ),
        _rule(
            "delete-git-ref",
            "Delete a Git branch or tag",
            r"git\s+((branch|tag)\s+"
            + _ARG
            + r"(--delete|-[dD])"
            + _END
            + r"|push\s+("
            + _ARG
            + r"(--delete|-d)\s|"
            + _ARG
            + r"\s:[a-zA-Z0-9_/-]))",
            "git branch -D 'old-work'",
            "git tag --list",
        ),
        _rule(
            "recursive-remove",
            "Force-remove files by absolute path, parent path or broad glob",
            r"rm\s+--?([a-z]*[rR][a-z]*f|[a-z]*f[a-z]*[rR])[a-z]*\s+"
            + r"""([^\s;&|]+[ 	]+)*['"]?(/|~/|\.\./|\*|\.\/\*)""",
            'sudo rm -rf "/tmp/example tree"',
            "rm -rf ./build",
        ),
        _rule(
            "drop-or-truncate",
            "Drop or truncate database objects",
            r"(?i:psql|mysql|mariadb|sqlite3|sqlcmd)\s+"
            + _ARG
            + r"""\s*['"](?i:DROP|TRUNCATE)\s""",
            """psql -c 'TRUNCATE TABLE example_events'""",
            """psql -c 'SELECT * FROM example_events'""",
        ),
        _rule(
            "kubernetes-delete",
            "Delete Kubernetes resources",
            r"kubectl\s+delete" + _END,
            "kubectl get pods && sudo kubectl delete pod example",
            "kubectl get pod example",
        ),
        _rule(
            "terraform-destroy",
            "Destroy Terraform-managed infrastructure",
            r"terraform\s+destroy" + _END,
            "terraform destroy -target=example_resource.sample",
            "terraform plan",
        ),
        _rule(
            "disk-sweep",
            "Format or overwrite disks",
            r"(mkfs(\.[a-z0-9]+)?\s|wipefs\s+(-a|--all)\s|"
            r"diskutil\s+(eraseDisk|partitionDisk|eraseVolume)\s|"
            r"dd\s+" + _ARG + r"of=['\"]?/dev/)",
            "sudo mkfs.ext4 /dev/example",
            "diskutil list",
        ),
        _rule(
            "permission-sweep",
            "Change file permissions or ownership recursively",
            r"(chmod|chown|chgrp)\s+" + _ARG + r"(-[a-zA-Z]*R[a-zA-Z]*|--recursive)\s",
            'sudo chown -R example "sample tree"',
            "chmod u+x ./example.sh",
        ),
    ],
)


def _codex_condition(condition: str) -> str:
    """Check both spellings when present. Missing both remains an evaluation error."""
    cmd = condition.replace("args.command", "args.cmd")
    return (
        f"(has(args.cmd) ? {cmd} : {condition}) || (has(args.command) && {condition})"
    )


def install_destructive_shell_rules(
    db: Session, *, account_id: str, workflow_id: UUID
) -> dict[str, int]:
    """Stage the preset together and keep existing rules ahead of new allows."""
    crud_account_halt.lock_account(db, account_id=account_id)
    workflow = crud_approval_workflow.get(db, id=workflow_id, account_id=account_id)
    if workflow is None:
        raise ValueError("Choose an approval workflow from this account.")
    created = 0
    updated = 0
    existing = 0
    for tool_name in SHELL_TOOLS:
        config, _ = get_or_create_tool_configuration_sync(
            db,
            values={
                "account_id": account_id,
                "tool_name": tool_name,
                "tool_source": "agent",
                "is_enabled": True,
            },
        )
        conditions = {
            rule.condition: _codex_condition(rule.condition)
            for rule in DESTRUCTIVE_SHELL_PRESET.rules
            if tool_name in CODEX_EXEC_TOOLS and rule.condition is not None
        }
        rules: list[dict[str, Any]] = [
            {
                "description": rule.label,
                "action": rule.action,
                "condition_expression": conditions.get(rule.condition, rule.condition)
                if rule.condition
                else rule.condition,
                "condition_type": "cel",
                "approval_workflow_id": workflow.id,
                "is_enabled": True,
            }
            for rule in DESTRUCTIVE_SHELL_PRESET.rules
        ]
        added, rebound = crud_tool_access_rule.stage_starter_rules(
            db,
            config_id=config.id,
            account_id=account_id,
            rules=rules,
            previous_conditions={new: old for old, new in conditions.items()},
        )
        created += added
        updated += rebound
        existing += len(rules) - added - rebound
    return {"created": created, "updated": updated, "existing": existing}


def preview_shell_rules(
    db: Session, *, account_id: str, workflow_id: UUID
) -> list[dict[str, Any]]:
    """Describe exact existing identities and the missing catalog entries."""
    from preloop.models.crud import crud_tool_configuration

    items = []
    for tool in SHELL_TOOLS:
        config = crud_tool_configuration.get_for_scope(
            db,
            account_id=account_id,
            tool_name=tool,
            tool_source="agent",
            mcp_server_id=None,
            managed_agent_id=None,
        )
        existing = (
            crud_tool_access_rule.get_multi_by_config(
                db, config_id=str(config.id), account_id=account_id
            )
            if config
            else []
        )
        for rule in DESTRUCTIVE_SHELL_PRESET.rules:
            expression = (
                _codex_condition(rule.condition)
                if tool in CODEX_EXEC_TOOLS and rule.condition is not None
                else rule.condition
            )
            row = next(
                (
                    r
                    for r in existing
                    if r.action == rule.action and r.condition_expression == expression
                ),
                None,
            )
            if row is None and expression != rule.condition:
                row = next(
                    (
                        r
                        for r in existing
                        if r.action == rule.action
                        and r.condition_expression == rule.condition
                        and r.description == rule.label
                        and r.condition_type == "cel"
                    ),
                    None,
                )
            state = (
                "Add"
                if row is None
                else "Unchanged"
                if row.is_enabled
                and row.condition_expression == expression
                and row.approval_workflow_id == workflow_id
                else "Replace"
            )
            items.append(
                dict(
                    tool=tool,
                    label=rule.label,
                    id=str(row.id) if row else None,
                    catalog_id=rule.id,
                    state=state,
                )
            )
    return items
