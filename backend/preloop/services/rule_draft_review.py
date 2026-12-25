"""Compare explicit every-call requests with a generated MCP rule preview."""

import re
from typing import Any

from preloop.services.policy.schema import PolicyDocument, ToolCondition, ToolDefinition
from preloop.services.policy_references import ToolInventory, describe_rule
from preloop.services.rule_edit import tool_key
from preloop.services.tool_access_intent import Action, class_actions

Decisions = dict[tuple[str, str], Action]
_VERBS: dict[str, Action] = {
    "allow": "allow",
    "require approval": "require_approval",
    "deny": "deny",
    "block": "deny",
}
_REQUEST = {
    "allow": "allow",
    "deny": "block",
    "require_approval": "require approval for",
}
_RESULT = {
    "allow": "allows it",
    "deny": "blocks it",
    "require_approval": "requires approval",
    "unmatched": "has no matching rule",
}


def named_decisions(
    prompt: str, inventory: ToolInventory, server: str | None, tool: str | None
) -> Decisions:
    """Parse complete lists only, so qualifiers never become blanket grants."""
    text = " ".join(prompt.split()).strip(" .!")
    if class_actions(text, server or ""):
        return {}
    if server:
        resolved = inventory._server(server)
        if not resolved:
            return {}
        label = rf"(?:{re.escape(resolved.name)}|{re.escape(resolved.display_name)})"
        text = re.sub(
            rf"^(?:on|for) {label}[,:]? | (?:on|for) {label}(?=$|[,;]| without approval)",
            "",
            text,
            flags=re.I,
        )
    text = re.sub(r"^please ", "", text, flags=re.I)
    decisions: Decisions = {}
    action: Action | None = None
    parts = re.split(r"[,;] *(?:(?:and|but) )?| (?:and|but) ", text, flags=re.I)
    for part in parts:
        match = re.match(r"(allow|deny|block|require approval) ", part, re.I)
        if match:
            action = _VERBS[match[1].lower()]
            part = part[match.end() :]
            if action == "require_approval":
                part = re.sub(r"^(?:for|on) ", "", part, flags=re.I)
            part = re.sub(
                r"^(?:(?:every call|all calls) to |(?:the )?tools? )",
                "",
                part,
                flags=re.I,
            )
        if not action:
            return {}
        if action == "allow":
            part = re.sub(r" without approval$", "", part, flags=re.I)
        # A mixed request can include an access class even when the entire
        # prompt did not match the class grammar. Quoted names stay literal.
        if class_actions(f"{_REQUEST[action]} {part}"):
            return {}
        name = part.strip("`'\"")
        if not re.fullmatch(r"[\w.-]+", name):
            return {}
        owner, found = inventory.find(server or "mcp", name)
        if not owner or (tool and name != tool):
            continue
        if (
            not found
            and len(parts) == 1
            and name == part
            and not re.search(r"[_\d.-]", name)
            and not re.search(r"\b(?:tools?|calls? to) ", text, re.I)
            and not inventory.find("mcp", name)[1]
        ):
            # Ordinary nouns such as "refunds" are not necessarily tool names.
            continue
        key = (owner.name, name)
        if key in decisions and decisions[key] != action:
            return {}
        decisions[key] = action
    return decisions


def review_decisions(
    requested: Decisions, result: dict[str, Any], inventory: ToolInventory
) -> tuple[list[str], Decisions]:
    """List omitted prose and mismatches, returning only editable differences."""
    notices = []
    edits: Decisions = {}
    for (server, name), action in requested.items():
        rows = [
            m
            for m in result["tool_matches"]
            if (m["server"], m["tool"]) == (server, name)
        ]
        asked = f"You asked to {_REQUEST[action]} {name}"
        if not rows or not inventory.find(server, name)[1]:
            notices.append(f"{asked}. No such tool on {server}.")
            continue
        if any(m["conditional"] for m in rows) or len(rows) > 1:
            notices.append(
                f"{asked} on every call. This draft has conditional or overlapping "
                "rules. Applying your request replaces the active tool rules."
            )
            edits[server, name] = action
        elif rows[0]["action"] != action:
            actual = _RESULT.get(rows[0]["action"], "uses another decision")
            notices.append(f"{asked}. This draft {actual}.")
            edits[server, name] = action
        elif not _described(result, server, name, action):
            notices.append(f"{asked}. The draft does, but the summary omits it.")
    return notices, edits


def _described(result: dict[str, Any], server: str, name: str, action: Action) -> bool:
    """Check the rendered sentences, excluding removed rules and other tools."""
    # Approval sentences can end with any workflow name.
    sentence = describe_rule(
        server_label=server,
        tool_name=name,
        condition=ToolCondition.model_validate(
            {"expression": "true", "action": action}
        ),
        workflow="{workflow}",
    ).split("{workflow}")[0]
    lines = result.get("already") or [
        line
        for change in result.get("changes", [])
        if (change["server_label"], change["tool"]) == (server, name)
        for line in change["sentences"]
    ]
    return any(line.startswith(sentence) for line in lines)


def tools_by_target(
    inventory: ToolInventory,
    policy: PolicyDocument | None,
) -> dict[tuple[str, str], ToolDefinition]:
    """Resolve wildcard entries without overriding more specific routes."""
    entries: dict[tuple[str, str], ToolDefinition] = {}
    for entry in policy.tools or [] if policy else []:
        key = tool_key(entry)
        if key[0] == "mcp":
            owner, _ = inventory.find(*key)
            if owner:
                key = (owner.name.lower(), entry.name)
            entries.setdefault(key, entry)
        else:
            entries[key] = entry
    return entries


def apply_decisions(
    document: PolicyDocument,
    edits: Decisions,
    inventory: ToolInventory,
    current: PolicyDocument | None,
) -> None:
    """Replace active rules only on the exact preview targets, keeping disabled tools off."""
    tools = list(document.tools or [])
    targets = tools_by_target(inventory, document)
    before = tools_by_target(inventory, current)
    for (server, name), action in edits.items():
        key = server.lower(), name
        entry = targets.get(key)
        if not entry:
            prior = before.get(key)
            entry = ToolDefinition.model_validate(
                {
                    "name": name,
                    "source": server,
                    "enabled": prior.enabled if prior else True,
                }
            )
            tools.append(entry)
        entry.conditions = [
            *(c for c in entry.conditions or [] if not c.enabled),
            ToolCondition.model_validate({"expression": "true", "action": action}),
        ]
    document.tools = tools
