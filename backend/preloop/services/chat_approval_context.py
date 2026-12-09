"""Shared display context for approval notifications on chat providers."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Mapping
from typing import Any

import celpy

from preloop.models import models
from preloop.services.cel_programs import compile_cel_program
from preloop.services.mcp_catalog import amount_phrases
from preloop.services.runner_flow_consent_context import (
    RUNNER_FLOW_CONTEXT_KEY,
    runner_flow_summary,
)
from preloop.utils.redaction import (
    REDACTED_STRING,
    omit_preloop_markers,
    redact_agent_config,
    redact_dict,
)

# With no rule operands, preview common target fields and list other names.
_TARGET_FIELDS = {
    "action",
    "branch",
    "environment",
    "limit",
    "path",
    "record",
    "repo",
    "repository",
    "resource",
    "target",
}
_CONTENT_FIELD = re.compile(
    r"(?:^|[_-])(?:prompts?|contents?|body|patch|diff|instructions?|messages?|"
    r"files?|documents?|text|code|stdin)(?:[_-]|$)",
    re.IGNORECASE,
)


def shorten(value: str, limit: int) -> str:
    """Truncate with an ellipsis, counting supplementary Unicode conservatively."""
    encoded = value.encode("utf-16-le", errors="replace")
    if len(encoded) <= 2 * limit:
        return value
    return encoded[: 2 * max(0, limit - 1)].decode("utf-16-le", errors="ignore") + "…"


def _display(value: Any, limit: int = 160) -> str:
    """Display bounded single-line text with recognized credentials removed."""
    return shorten(" ".join(redact_agent_config(str(value)).split()), limit)


def _mapping(value: Any) -> Mapping[str, Any]:
    """Read an optional mapping from a snapshot."""
    return value if isinstance(value, Mapping) else {}


def _joined(*values: Any) -> str:
    """Join the available display labels."""
    return " · ".join(str(value) for value in values if value)


def _time_limit(seconds: Any) -> str:
    """Format the wall-clock limit as the console does."""
    if type(seconds) is not int or seconds <= 0:
        return ""
    if seconds < 60:
        return f"{seconds}s"
    hours, minutes = divmod((seconds + 30) // 60, 60)
    if hours and minutes:
        return f"{hours}h {minutes}m"
    return f"{hours}h" if hours else f"{minutes}m"


def _runner_rows(context: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Extract the console facts that determine what the owner is allowing."""
    runner = _mapping(context.get("runner"))
    device = _mapping(runner.get("device"))
    name = runner.get("name") or "your runner"
    hostname = device.get("hostname")
    rows = [
        (
            "Runner",
            _joined(name, hostname if hostname != name else None, device.get("os")),
        ),
        ("Harness and model", _joined(context.get("harness"), context.get("model"))),
        ("Flow", _mapping(context.get("flow")).get("name")),
        ("Triggered by", _mapping(context.get("trigger")).get("label")),
        ("Push and publish", _mapping(context.get("publication")).get("label")),
        (
            "Time limit",
            _time_limit(_mapping(context.get("limits")).get("timeout_seconds")),
        ),
    ]
    return [(label, _display(value)) for label, value in rows if value]


def _cel_path(node: celpy.Expression) -> tuple[str | int, ...] | None:
    """Read only statically named members and constant indexes rooted at args."""
    while node.data in {"member", "primary"}:
        node = node.children[0]
    if node.data == "ident" and str(node.children[0]) == "args":
        return ()
    if node.data not in {"member_dot", "member_index"}:
        return None
    parent, key = node.children
    prefix = _cel_path(parent)
    if prefix is None:
        return None
    if node.data == "member_dot":
        return (*prefix, str(key))
    while isinstance(key, celpy.Expression) and len(key.children) == 1:
        if key.data == "literal":
            try:
                index = ast.literal_eval(str(key.children[0]))
            except (ValueError, SyntaxError):
                return None
            if type(index) in (str, int):
                return (*prefix, index)
            return None
        if key.data not in {
            "expr",
            "conditionalor",
            "conditionaland",
            "relation",
            "addition",
            "multiplication",
            "unary",
            "member",
            "primary",
        }:
            return None
        key = key.children[0]
    return None


def _argument_paths(context: dict[str, Any]) -> list[tuple[str | int, ...]]:
    """Extract argument operands without treating quoted text as a field name."""
    expression = str(context.get("expression") or "").strip()
    if not expression:
        return []
    if context.get("expression_type") != "cel":
        # Simple rules compare one dotted field to a literal on the right.
        match = re.match(
            r"^(?:args\.)?(\w+(?:\.\w+)*?)(?=\s*(?:[!=<>]|\.(?:contains|matches)\s*\())",
            expression,
        )
        return [tuple(match[1].split("."))] if match else []
    try:
        tree = compile_cel_program(expression).ast
        paths = dict.fromkeys(
            path for member in tree.find_data("member") if (path := _cel_path(member))
        )
    except (celpy.CELParseError, RecursionError):
        return []
    prefixes = {path[:-1] for path in paths}
    return [path for path in paths if path not in prefixes]


def _is_content_field(part: str) -> bool:
    """Match content names in snake case, kebab case or camel case."""
    normalized = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", part)
    return bool(_CONTENT_FIELD.search(normalized))


def _argument_preview(tool: str, args: dict[str, Any], context: dict[str, Any]) -> str:
    """Preview rule-referenced scalars without expanding containers or content."""
    money = dict(amount_phrases(tool, args))
    operands = _argument_paths(context)
    paths = operands or [(key,) for key in args]
    entries = list(money.values())
    for parts in paths:
        path = ""
        value: Any = args
        for part in parts:
            if isinstance(part, int):
                path += f"[{part}]"
                if value != REDACTED_STRING:
                    value = (
                        value[part]
                        if isinstance(value, list) and 0 <= part < len(value)
                        else None
                    )
            else:
                path += ("." if path else "") + part
                if value != REDACTED_STRING:
                    value = value.get(part) if isinstance(value, dict) else None
        if path in money:
            continue
        if value == REDACTED_STRING:
            display = REDACTED_STRING
        elif (
            isinstance(value, (dict, list))
            or any(_is_content_field(part) for part in parts if isinstance(part, str))
            or (not operands and parts[0] not in _TARGET_FIELDS)
        ):
            display = "(see details in Preloop)"
        else:
            safe_value = redact_agent_config(value)
            if isinstance(safe_value, str):
                safe_value = shorten(safe_value, 78)
            display = json.dumps(safe_value, ensure_ascii=False)
        entries.append(f"{_display(path, 45)}: {shorten(display, 85)}")
        if sum(map(len, entries)) > 350:
            break
    return shorten(" · ".join(entries), 365)


def approval_context(
    *,
    tool_name: str | None,
    summary: str | None = None,
    rule_context: dict[str, Any] | None = None,
    tool_args: dict[str, Any] | None = None,
    agent_name: str | None = None,
    api_key_name: str | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    """Build the headline and labeled facts for an already authorized approval.

    Args:
        tool_name: Name of the gated action.
        summary: Server-generated ask for runner consent.
        rule_context: Stored rule and optional runner snapshot.
        tool_args: Stored arguments after account-level redaction.
        agent_name: Display name of the requesting agent.
        api_key_name: Display name of its credential when no agent is known.

    Returns:
        A headline and bounded rows in display order.
    """
    context = rule_context or {}
    runner_flow = _mapping(context.get(RUNNER_FLOW_CONTEXT_KEY))
    if runner_flow:
        return _display(summary or runner_flow_summary(runner_flow), 360), _runner_rows(
            runner_flow
        )

    tool = _display(tool_name or "Unknown tool")
    headline = f"Allow {tool}?" if tool_name else "Preloop approval needs your review."
    if not tool_name:
        return headline, []
    caller = (
        ("API key", _display(api_key_name))
        if api_key_name and not agent_name
        else ("Agent", _display(agent_name or "Unidentified agent"))
    )
    args = omit_preloop_markers(redact_dict(tool_args or {}))
    arguments = _argument_preview(tool_name, args, context)
    rule_name = context.get("rule_name") or ""
    if rule_name and rule_name == str(context.get("expression") or "").strip():
        rule_name = "Access rule"
    rows = [
        caller,
        ("Tool", tool),
        ("Arguments", arguments),
        ("Rule", _display(rule_name)),
        ("Explanation", _display(context.get("explanation") or "")),
    ]
    return headline, [(label, value) for label, value in rows if value]


def approval_context_for_request(
    request: models.ApprovalRequest, *, api_key_name: str | None = None
) -> tuple[str, list[tuple[str, str]]]:
    """Adapt a stored approval to the same builder used for API responses."""
    from preloop.services.approval_review import policy_review

    review = policy_review(request)
    if review:
        return shorten(review.question, 500), [
            ("Rule", shorten(review.rule, 200)),
            ("Reason", shorten(review.reason, 300)),
        ]
    return approval_context(
        tool_name=request.tool_name,
        summary=getattr(request, "summary", None),
        rule_context=getattr(request, "rule_context", None),
        tool_args=request.tool_args,
        agent_name=getattr(request, "managed_agent_name", None),
        api_key_name=api_key_name,
    )


def escape_chat_markdown(value: str) -> str:
    """Escape markup that could add links, blocks or mentions to a prompt."""
    return re.sub(r"([\\`<>\[\]*~])", lambda match: "\\" + match[0], value)
