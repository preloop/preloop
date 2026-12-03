"""Explain, per extension identity, what actually stops it; no database I/O.

The answers here are the product's claim about enforcement, so each one is
backed by evidence: Claude Code managed settings were checked against real
Claude Code 2.1.332 from npm, and the runtime layer is Preloop's own
PreToolUse hook (``POST /agents/permission-check``).
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import TypedDict

from preloop.services.extension_policy_render import MCP_SERVER_NAME, PLUGIN_ID
from preloop.schemas.extension_policy import (
    EnforcementOptions,
    ExtensionEnforcement,
)

CLAUDE = "claude_code"
RUNTIME_KINDS = frozenset({"skill", "command", "subagent", "mcp_server"})


class _Identity(TypedDict):
    """Fields every status repeats."""

    agent_kind: str
    extension_kind: str
    extension_id: str
    approval_state: str
    total_devices: int


@dataclass(frozen=True)
class Mechanism:
    """A way one extension kind can be stopped for Claude Code devices."""

    option: str
    label: str
    per_name: bool


CLAUDE_OVERLAY = {
    "plugin": Mechanism(
        "block_unapproved_plugins",
        "Claude Code managed settings (enabledPlugins)",
        True,
    ),
    "mcp_server": Mechanism(
        "block_unapproved_mcp_servers",
        "Claude Code managed settings (deniedMcpServers)",
        True,
    ),
    "skill": Mechanism(
        "block_user_project_skills",
        "Claude Code managed settings (plugin-only skills)",
        False,
    ),
    "command": Mechanism(
        "block_user_project_skills",
        "Claude Code managed settings (plugin-only skills)",
        False,
    ),
    "hook": Mechanism(
        "managed_hooks_only",
        "Claude Code managed settings (managed hooks only)",
        False,
    ),
}

OPTION_LABELS = {
    "block_unapproved_plugins": "Block unapproved plugins",
    "block_unapproved_mcp_servers": "Block unapproved MCP servers",
    "block_user_project_skills": "Allow only plugin skills",
    "managed_hooks_only": "Allow only managed hooks",
    "deny_unapproved_at_runtime": "Deny calls to unapproved extensions",
}


def explain(
    *,
    agent_kind: str,
    extension_kind: str,
    extension_id: str,
    approval_state: str,
    options: EnforcementOptions,
    installed_on: Collection[str],
    delivered_current: Collection[str],
) -> ExtensionEnforcement:
    """Say how one identity is stopped, would be stopped, or why it cannot be.

    Args:
        agent_kind: Agent the decision applies to.
        extension_kind: plugin, skill, command, hook or mcp_server.
        extension_id: Identity the decision names.
        approval_state: approved, unapproved or unknown.
        options: Saved account enforcement options.
        installed_on: Fingerprints of devices where the identity is present.
        delivered_current: Fingerprints holding today's overlay revision.

    Returns:
        The status shown beside the approval control.
    """
    base: _Identity = {
        "agent_kind": agent_kind,
        "extension_kind": extension_kind,
        "extension_id": extension_id,
        "approval_state": approval_state,
        "total_devices": len(installed_on),
    }
    if approval_state != "unapproved":
        return ExtensionEnforcement(
            **base, status="n_a", reason="Only Unapproved extensions are blocked."
        )
    runtime = extension_kind in RUNTIME_KINDS
    overlay = CLAUDE_OVERLAY.get(extension_kind) if agent_kind == CLAUDE else None
    if overlay and overlay.per_name:
        pattern = PLUGIN_ID if extension_kind == "plugin" else MCP_SERVER_NAME
        if not pattern.fullmatch(extension_id):
            overlay = None
    if overlay and overlay.per_name:
        delivered = len(set(installed_on) & set(delivered_current))
        if options.deliver_to_devices and getattr(options, overlay.option):
            return ExtensionEnforcement(
                **base,
                status="blocked",
                mechanism=overlay.label,
                blocked_devices=delivered,
                reason=(
                    f"Blocked on {delivered} of {len(installed_on)} devices. "
                    "A device counts once it reports today's settings file."
                ),
            )
        missing = (
            [] if getattr(options, overlay.option) else [OPTION_LABELS[overlay.option]]
        )
        if not options.deliver_to_devices:
            missing.append("Deliver to devices")
        return ExtensionEnforcement(
            **base,
            status="will_block",
            mechanism=overlay.label,
            reason=(
                "Will be blocked when enforcement is enabled: turn on "
                + " and ".join(missing)
                + "."
            ),
        )
    blanket = (
        overlay is not None
        and not overlay.per_name
        and ":" not in extension_id
        and options.deliver_to_devices
        and getattr(options, overlay.option)
    )
    if overlay and blanket:
        delivered = len(set(installed_on) & set(delivered_current))
        return ExtensionEnforcement(
            **base,
            status="blocked",
            mechanism=overlay.label,
            blocked_devices=delivered,
            reason=(
                f"Blocked on {delivered} of {len(installed_on)} devices, together "
                f"with every other user and project {extension_kind}."
            ),
        )
    if runtime and options.deny_unapproved_at_runtime:
        return ExtensionEnforcement(
            **base,
            status="runtime_denied",
            mechanism="Preloop approval hook (PreToolUse)",
            reason=(
                "Calls are denied by the Preloop approval hook on devices where "
                "it is installed. The extension stays installed and is not "
                "removed from the agent."
            ),
        )
    if runtime:
        return ExtensionEnforcement(
            **base,
            status="will_block",
            mechanism="Preloop approval hook (PreToolUse)",
            reason=(
                "Will be blocked when enforcement is enabled: turn on Deny "
                "calls to unapproved extensions."
            ),
        )
    if overlay:
        return ExtensionEnforcement(
            **base,
            status="cannot_block",
            mechanism=overlay.label,
            reason=(
                f"Cannot be blocked for {extension_kind} on Claude Code by name: "
                f"Claude Code can only block all of them. Turn on "
                f"{OPTION_LABELS[overlay.option]} to allow only managed or "
                "plugin-provided ones."
            ),
        )
    return ExtensionEnforcement(
        **base,
        status="cannot_block",
        reason=(
            f"Cannot be blocked for {extension_kind} on {agent_kind}: the agent "
            "has no managed setting for it and its use is not a tool call the "
            "Preloop hook sees. Remove it on the device."
        ),
    )
