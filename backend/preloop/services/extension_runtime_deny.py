"""Match a native tool call to an Unapproved extension; no database I/O.

Preloop's PreToolUse hook already sends every native call to
``/agents/permission-check``. When an account turns on
``deny_unapproved_at_runtime``, a Skill call naming an Unapproved skill or
command, or an MCP call to an Unapproved server, is denied there. Agents keep
their existing hook failure policy: when Preloop cannot be reached the hook
fails closed unless it was installed with ``--fail-open``.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

SKILL_TOOLS = frozenset({"Skill"})


class Decision(Protocol):
    """Only these approval fields are read."""

    agent_kind: str
    extension_kind: str
    extension_id: str
    approval_state: str


@dataclass(frozen=True)
class Target:
    """The extension identity a tool call would use."""

    kinds: tuple[str, ...]
    extension_id: str


def call_target(tool_name: str, tool_input: Mapping[str, Any]) -> Target | None:
    """Return the skill or MCP server a native call invokes, if any.

    Args:
        tool_name: Native tool name, e.g. ``Skill`` or ``mcp__github__search``.
        tool_input: Native tool arguments.

    Returns:
        The identity to check, or None for ordinary tools.
    """
    if tool_name in SKILL_TOOLS:
        name = tool_input.get("skill") or tool_input.get("command")
        if isinstance(name, str) and name.strip():
            return Target(("skill", "command"), name.strip().lstrip("/"))
        return None
    if tool_name.startswith("mcp__"):
        server = tool_name[len("mcp__") :].split("__", 1)[0]
        if server and not server.startswith("plugin_"):
            return Target(("mcp_server",), server)
    return None


def denial_reason(
    target: Target, agent_kinds: Iterable[str], decisions: Iterable[Decision]
) -> str | None:
    """Return a denial message when the target is Unapproved for this agent.

    A plugin skill (``plugin:skill``) is also denied when its plugin is
    Unapproved, matched on the plugin name before ``@marketplace``.

    Args:
        target: Identity from ``call_target``.
        agent_kinds: Approval agent kinds this caller counts as.
        decisions: The account's decisions.

    Returns:
        A user-facing reason, or None when the call may proceed to policy.
    """
    kinds = set(agent_kinds)
    plugin = target.extension_id.split(":", 1)[0] if ":" in target.extension_id else ""
    for row in decisions:
        if row.approval_state != "unapproved" or row.agent_kind not in kinds:
            continue
        if (
            row.extension_kind in target.kinds
            and row.extension_id == target.extension_id
        ):
            label = "MCP server" if row.extension_kind == "mcp_server" else "skill"
            return (
                f"Blocked by Preloop: the {label} '{target.extension_id}' is "
                "Unapproved for this account. Ask an administrator to review it "
                "in Extensions."
            )
        if (
            plugin
            and "skill" in target.kinds
            and row.extension_kind == "plugin"
            and row.extension_id.split("@", 1)[0] == plugin
        ):
            return (
                f"Blocked by Preloop: the plugin '{row.extension_id}' that "
                f"provides '{target.extension_id}' is Unapproved for this account."
            )
    return None
