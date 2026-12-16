"""Match a native call to an extension decision; no database I/O.

Preloop's PreToolUse hook already sends every native call to
``/agents/permission-check``. When an account turns on
``deny_unapproved_at_runtime``, these are denied there:

- a Skill call naming an Unapproved skill or command, a typed slash command
  (sent by the ``UserPromptExpansion`` hook as ``SlashCommand``) naming one,
  an Agent call naming an Unapproved custom subagent, or an MCP call to an
  Unapproved server;
- a skill, command or subagent that is Approved with pinned content but
  whose definition on the device now hashes to something nobody reviewed.

Claude Code only runs the definition on disk, so a changed definition cannot
fall back to the approved copy: it is denied until a lead pins the new hash or
the reviewed files are restored. Agents keep their existing hook failure
policy: when Preloop cannot be reached the hook fails closed unless it was
installed with ``--fail-open``.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Mapping, Protocol
from urllib.parse import quote

SKILL_TOOLS = frozenset({"Skill", "SlashCommand"})
AGENT_TOOLS = frozenset({"Agent", "Task"})
KIND_LABELS = {
    "mcp_server": "MCP server",
    "skill": "skill",
    "command": "command",
    "subagent": "custom subagent",
}

#: The wording every governed route uses for a denied extension. This is the
#: source; ``tests/fixtures/claude_org_plugin/denial_messages.json`` mirrors it
#: (a test keeps them equal) and the CLI's tests check its hook against that
#: fixture, so the plugin, the CLI hook and the server say the same thing.
MESSAGES: dict[str, str] = {
    "undecided": (
        "Blocked by Preloop: the {label} '{id}' has not been reviewed for this "
        "account yet, and this account blocks extensions nobody has approved."
    ),
    "review_hint": (
        "The tool did not run. Ask an administrator to review it in "
        "Console > Extensions ({url}) before asking Claude to retry."
    ),
}


def undecided_reason(kind: str, extension_id: str) -> str:
    """Why a call to an extension nobody has decided on is denied under Block.

    Args:
        kind: Extension kind (``skill``, ``command``, ``subagent`` or
            ``mcp_server``).
        extension_id: The extension's id.

    Returns:
        The user-facing reason, without the console link.
    """
    label = KIND_LABELS.get(kind, kind)
    return MESSAGES["undecided"].format(label=label, id=extension_id)


def review_url(base_url: str, agent_kind: str, kind: str, extension_id: str) -> str:
    """Console page where an administrator decides on one extension.

    Args:
        base_url: Public Preloop URL.
        agent_kind: Approval agent kind, e.g. ``claude_code``.
        kind: Extension kind.
        extension_id: Extension id.

    Returns:
        The absolute URL of the extension's Compliance page.
    """
    parts = (agent_kind, kind, extension_id)
    path = "/".join(quote(str(part), safe="") for part in parts)
    return f"{base_url.rstrip('/')}/console/settings/compliance/extensions/{path}"


def discovery_url(base_url: str, agent_kind: str, kind: str, extension_id: str) -> str:
    """Open the canonical account-wide review and never retry the original call."""
    path = "/".join(quote(part, safe="") for part in (agent_kind, kind, extension_id))
    return f"{base_url.rstrip('/')}/console/agents/extensions/{path}?review=1"


def with_review_hint(reason: str, url: str | None) -> str:
    """Append the CLI's "review it in Console > Extensions" sentence.

    Args:
        reason: The denial reason.
        url: The extension's console page, or None to leave the reason as is.

    Returns:
        The reason a hook shows when it cannot attach a separate link.
    """
    if not url:
        return reason
    return f"{reason} {MESSAGES['review_hint'].format(url=url)}"


class Decision(Protocol):
    """Only these approval fields are read.

    An approved row may also carry ``pinned_hashes``, the reviewed content
    hashes, and ``content_scope``, both read with ``getattr`` so plain
    approval rows still qualify.
    """

    agent_kind: str
    extension_kind: str
    extension_id: str
    approval_state: str


@dataclass(frozen=True)
class Target:
    """The extension identity a call would use, with its hash on the device."""

    kinds: tuple[str, ...]
    extension_id: str
    content_hash: str | None = None
    content_status: str | None = None
    content_kind: str | None = None


def call_target(
    tool_name: str,
    tool_input: Mapping[str, Any],
    content_hash: str | None = None,
    content_status: str | None = None,
    content_kind: str | None = None,
) -> Target | None:
    """Return the skill, command, agent or MCP server a native call invokes.

    Args:
        tool_name: Native tool name, e.g. ``Skill``, ``Agent`` or
            ``mcp__github__search``. ``SlashCommand`` is a typed command.
        tool_input: Native tool arguments.
        content_hash: Hash of the invoked definition as the device hashed it
            for inventory, when the hook could resolve it.
        content_status: Why a definition the hook found has no hash
            (``too_large`` or ``unreadable``).
        content_kind: Kind of the definition the hook resolved and hashed.
            A skill and a command can share a name, so only that kind's
            pins are compared.

    Returns:
        The identity to check, or None for ordinary tools.
    """
    if tool_name in SKILL_TOOLS:
        name = tool_input.get("skill") or tool_input.get("command")
        if isinstance(name, str) and name.strip():
            # A typed command carries its arguments after the name.
            ident = name.strip().lstrip("/").split(None, 1)[0]
            kind = content_kind if content_kind in ("skill", "command") else None
            return Target(
                ("skill", "command"), ident, content_hash, content_status, kind
            )
        return None
    if tool_name in AGENT_TOOLS:
        name = tool_input.get("subagent_type")
        if isinstance(name, str) and name.strip():
            return Target(("subagent",), name.strip(), content_hash, content_status)
        return None
    if tool_name.startswith("mcp__"):
        server = tool_name[len("mcp__") :].split("__", 1)[0]
        if server and not server.startswith("plugin_"):
            return Target(("mcp_server",), server)
    return None


def denial_reason(
    target: Target, agent_kinds: Iterable[str], decisions: Iterable[Decision]
) -> str | None:
    """Return only the reason from ``denial``; see there."""
    found = denial(target, agent_kinds, decisions)
    return found[0] if found else None


def denial(
    target: Target, agent_kinds: Iterable[str], decisions: Iterable[Decision]
) -> tuple[str, Decision] | None:
    """Return a denial message when the target may not run for this agent.

    A plugin definition (``plugin:name``) is also denied when its plugin is
    Unapproved, matched on the plugin name before ``@marketplace``.

    Args:
        target: Identity from ``call_target``.
        agent_kinds: Approval agent kinds this caller counts as.
        decisions: The account's decisions; approved rows may carry
            ``pinned_hashes``.

    Returns:
        A user-facing reason and the decision row that denied the call, or
        None when the call may proceed to policy.
    """
    kinds = set(agent_kinds)
    plugin = target.extension_id.split(":", 1)[0] if ":" in target.extension_id else ""
    for row in decisions:
        if row.agent_kind not in kinds:
            continue
        same = (
            row.extension_kind in target.kinds
            and row.extension_id == target.extension_id
        )
        label = KIND_LABELS.get(row.extension_kind, row.extension_kind)
        if same and target.content_kind and row.extension_kind != target.content_kind:
            # The device resolved the other definition of this name.
            continue
        if same and row.approval_state == "approved":
            reason = _drift_reason(
                target,
                label,
                getattr(row, "pinned_hashes", ()),
                getattr(row, "content_scope", None),
            )
            if reason:
                return reason, row
            continue
        if row.approval_state != "unapproved":
            continue
        if same:
            return (
                f"Blocked by Preloop: the {label} '{target.extension_id}' is "
                "Unapproved for this account. Ask an administrator to review it "
                "in Extensions."
            ), row
        if (
            plugin
            and "mcp_server" not in target.kinds
            and row.extension_kind == "plugin"
            and row.extension_id.split("@", 1)[0] == plugin
        ):
            return (
                f"Blocked by Preloop: the plugin '{row.extension_id}' that "
                f"provides '{target.extension_id}' is Unapproved for this account."
            ), row
    return None


def _drift_reason(
    target: Target, label: str, pins: Iterable[str], scope: str | None = None
) -> str | None:
    """Deny an approved definition whose device hash is not a pinned one.

    ``scope="any"`` approves any content. An ``exact`` approval guards content
    even with nothing pinned yet; a NULL scope with no pins is a name approval
    from before Approve pinned content and keeps approving any content.
    """
    if scope == "any":
        return None
    reviewed = set(pins)
    if not reviewed and (scope != "exact" or not target.content_hash):
        return None
    if not target.content_hash:
        if target.content_status not in ("too_large", "unreadable"):
            return None
        return (
            f"Blocked by Preloop: the {label} '{target.extension_id}' could not "
            f"be verified against its approved content ({target.content_status} "
            "on this device). Ask your lead to review it in Extensions."
        )
    if target.content_hash in reviewed:
        return None
    short = target.content_hash.removeprefix("sha256:")[:12]
    return (
        f"Blocked by Preloop: the {label} '{target.extension_id}' changed since "
        f"it was approved (content {short} is not a reviewed version). Claude "
        "Code can only run the copy on disk, so ask your lead to review the "
        "change in Extensions, or restore the approved files."
    )


#: Sample native calls and the (kinds, id) :func:`call_target` gives them.
#: The plugin's shell extraction (#2863) and the CLI's (#2867) are tested
#: against the same table, published as
#: ``tests/fixtures/claude_org_plugin/tool_inputs.json``. ``None`` means the
#: call is not an extension invocation.
SAMPLE_TOOL_INPUTS: tuple[
    tuple[str, dict[str, Any], tuple[tuple[str, ...], str] | None], ...
] = (
    ("Skill", {"skill": "release-notes"}, (("skill", "command"), "release-notes")),
    ("Skill", {"skill": "  pdf-tools  "}, (("skill", "command"), "pdf-tools")),
    ("Skill", {"command": "/review 42"}, (("skill", "command"), "review")),
    ("SlashCommand", {"command": "/deploy staging"}, (("skill", "command"), "deploy")),
    (
        "SlashCommand",
        {"command": "/plugin:lint --fix"},
        (("skill", "command"), "plugin:lint"),
    ),
    ("Agent", {"subagent_type": "code-reviewer"}, (("subagent",), "code-reviewer")),
    ("Task", {"subagent_type": "planner", "prompt": "x"}, (("subagent",), "planner")),
    (
        "Agent",
        {"subagent_type": " approved helper "},
        (("subagent",), "approved helper"),
    ),
    ("Task", {"subagent_type": " /planner "}, (("subagent",), "/planner")),
    ("mcp__example-db__query", {"sql": "select 1"}, (("mcp_server",), "example-db")),
    ("mcp__github__search_code", {}, (("mcp_server",), "github")),
    ("mcp__plugin_formatter_fmt__run", {}, None),
    ("Skill", {}, None),
    ("Bash", {"command": "ls"}, None),
)
