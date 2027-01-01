"""Shared display context for approval notifications on chat providers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_request
from preloop.services.approval_batches import chat_batch_summary
from preloop.services.mcp_catalog import amount_phrases
from preloop.services.runner_flow_consent_context import (
    RUNNER_FLOW_CONTEXT_KEY,
    runner_flow_summary,
)
from preloop.services.sensitive_data.reference import (
    POLICY_HELD_ARGS_KEY,
    SEALED_ARGS_KEY,
    is_reference_record,
)
from preloop.utils.redaction import (
    CONFIG_REDACTED,
    REDACTED_STRING,
    omit_preloop_markers,
    redact_agent_config,
    redact_dict,
)
from preloop.utils.secret_scrubbing import scrub_secrets

# Missing settings follow these defaults, including for existing accounts.
# Only the person who decides reads a direct message. A channel has other readers.
DIRECT_CONTENT_DEFAULT = True
CHANNEL_CONTENT_DEFAULT = False
CONTENT_SETTING = "approval_chat_content"
CONTENT_PREVIEW = 1800


def content_settings(account: models.Account) -> dict[str, bool]:
    """Resolve each destination independently and reject non-boolean opt-ins."""
    saved = _mapping((account.meta_data or {}).get(CONTENT_SETTING))
    return {
        "direct_messages": saved.get("direct_messages", DIRECT_CONTENT_DEFAULT) is True,
        "channels": saved.get("channels", CHANNEL_CONTENT_DEFAULT) is True,
    }


def content_allowed(
    db: Session,
    account: models.Account,
    request: models.ApprovalRequest,
    *,
    direct: bool,
    actor: models.User | None = None,
) -> bool:
    """Check a routed recipient or the non-private console scope for a channel."""
    from preloop.api.auth.permissions import has_permission

    destination = "direct_messages" if direct else "channels"
    if not account.is_active or not content_settings(account)[destination]:
        return False
    if direct and actor is None:
        return False
    if actor is not None and not (
        actor.is_active
        and actor.account_id == account.id
        and has_permission(actor, "view_approvals", db)
        and has_permission(actor, "decide_approvals", db)
    ):
        return False
    return bool(
        request.account_id == account.id
        and _shareable(request)
        and crud_approval_request.get_visible(
            db,
            request_id=request.id,
            account_id=account.id,
            viewer_id=actor.id if direct and actor else None,
        )
        is not None
    )


def _shareable(request: models.ApprovalRequest) -> bool:
    """Only ordinary stored arguments may be expanded. Never unseal originals."""
    context = request.rule_context or {}
    return not (
        call_kept_back(request)
        or context.get("approver_view") == "redacted"
        or context.get("source") in {"model_io_rule", "sensitive_data_rule"}
        or context.get("held_spans")
        or context.get("connection_note_review")
        or context.get("runner_flow")
        or getattr(request, "requester_session_digest", None)
        == models.ApprovalRequest.UNKNOWN_LEGACY_REQUESTER
    )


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


def _is_content_field(part: str) -> bool:
    """Match content names in snake case, kebab case or camel case."""
    normalized = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", part)
    return bool(_CONTENT_FIELD.search(normalized))


def _content_value(key: str, value: Any) -> bool:
    """Allow only small identifier tokens under explicit id or ids suffixes."""
    if not _is_content_field(key):
        return False
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
    if not re.search(r"[_-]ids?$", name, re.I) or _CREDENTIAL_NAME.search(name):
        return True
    values = (
        value if isinstance(value, list) and name.lower().endswith("ids") else [value]
    )
    return not (
        1 <= len(values) <= 16
        and all(
            type(item) in (str, int)
            and len(str(item)) <= 128
            and re.fullmatch(r"(?:[A-Za-z0-9_-]+|[0-9]+\.[0-9]+)", str(item))
            and scrub_secrets(str(item)) == str(item)
            for item in values
        )
    )


def _hide_content(value: Any) -> Any:
    """Hide message and file content at every depth of a chat preview."""
    if isinstance(value, dict):
        return {
            redact_agent_config(key): "hidden, open in Preloop"
            if _content_value(key, item) and item != REDACTED_STRING
            else _hide_content(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_hide_content(item) for item in value]
    return value


BATCH_LABEL = "Batch amounts"


#: Label of what an approver changed in the arguments.
CHANGED_LABEL = "Changed by an approver"


def _changed_text(changes: list[dict[str, Any]] | None) -> str:
    """Name each changed argument with the value the agent had sent."""
    parts = []
    for change in changes or ():
        name = str(change.get("name"))
        shown = _display(name, 60)
        if change.get("added"):
            parts.append(f"{shown} (added)")
            continue
        before = _hide_content(redact_agent_config({name: change.get("before")}))
        value = next(iter(before.values()), None)
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        was = _display(text or "empty", 120)
        parts.append(
            f"{shown} ({'removed, ' if change.get('removed') else ''}was {was})"
        )
    return shorten("; ".join(parts), 900)


def _argument_rows(
    tool: str, args: dict[str, Any], *, include_batches: bool
) -> list[tuple[str, str]]:
    """Put catalog amounts and target identifiers ahead of optional details."""
    safe = _hide_content(redact_dict(redact_agent_config(args)))
    money = dict(amount_phrases(tool, safe))
    rows = list(money.items())
    if include_batches and (summary := chat_batch_summary(safe)):
        rows.insert(0, (BATCH_LABEL, summary))
    priority = {"method", "path", "target", "resource", "id", "destination"}
    for key in sorted(safe, key=lambda name: name.lower() not in priority):
        if key in money:
            continue
        if len(rows) >= 16:
            rows.append(("More arguments", "Open in Preloop"))
            break
        value = safe[key]
        display = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        )
        label = _display(key, 60) or "Argument"
        if label in {
            BATCH_LABEL,
            "Agent",
            "API key",
            "Tool",
            "Server",
            "Rule",
            "Requests",
            "Statements",
            "Explanation",
            "Agent reason",
        }:
            label = f"Argument {label}"
        rows.append((label, _display(display, 160) or '""'))
    return rows


def chat_requester(name: str | None) -> str:
    """Keep the complete signed-in label within chat limits, including Unicode."""
    return _display(name, 512) if name else ""


def approval_context(
    *,
    tool_name: str | None,
    summary: str | None = None,
    agent_reasoning: str | None = None,
    rule_context: dict[str, Any] | None = None,
    tool_args: dict[str, Any] | None = None,
    server_name: str | None = None,
    agent_name: str | None = None,
    api_key_name: str | None = None,
    argument_changes: list[dict[str, Any]] | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    """Build the headline and labeled facts for an already authorized approval.

    Args:
        tool_name: Name of the gated action.
        agent_reasoning: Untrusted reason supplied by the caller.
        summary: Server-generated ask for runner consent.
        rule_context: Stored rule and optional runner snapshot.
        tool_args: Stored arguments after account-level redaction.
        server_name: Display name of the tool server.
        agent_name: Display name of the requesting agent.
        api_key_name: Display name of its credential when no agent is known.
        argument_changes: What an approver changed, with the display redaction.

    Returns:
        A headline and bounded rows in display order.
    """
    context = rule_context or {}
    runner_flow = _mapping(context.get(RUNNER_FLOW_CONTEXT_KEY))
    if runner_flow:
        rows = _runner_rows(runner_flow)
        if agent_name:
            rows.insert(0, ("Asked by", chat_requester(agent_name)))
        return _display(summary or runner_flow_summary(runner_flow), 360), rows

    tool = _display(tool_name or "Unknown tool")
    headline = f"Allow {tool}?" if tool_name else "Preloop approval needs your review."
    if not tool_name:
        return headline, []
    caller = (
        ("API key", _display(api_key_name))
        if api_key_name and not agent_name
        else ("Agent", chat_requester(agent_name) or "Unidentified agent")
    )
    args = omit_preloop_markers(tool_args or {})
    arguments = (
        [("Arguments", "(reference only)")]
        if is_reference_record(tool_args) or context.get("reference_only")
        else _argument_rows(
            tool_name, args, include_batches=not context.get("tool_args_redacted")
        )
    )
    rule_name = context.get("rule_name") or ""
    if rule_name and rule_name == str(context.get("expression") or "").strip():
        rule_name = "Access rule"
    rows = [
        ("Agent reason", _display(agent_reasoning or "", 500)),
        caller,
        ("Tool", tool),
        ("Server", _display(server_name or "")),
        (CHANGED_LABEL, _changed_text(argument_changes)),
        ("Rule", _display(rule_name)),
        ("Explanation", _display(context.get("explanation") or "")),
    ]
    requester = f"API key {caller[1]}" if caller[0] == "API key" else caller[1]
    headline = f"{requester} wants to run {tool}"
    inspection = context.get("sql_inspection") or context.get("code_inspection")
    if (
        inspection
        and tool_args
        and not (
            is_reference_record(tool_args)
            or context.get("reference_only")
            or context.get("tool_args_redacted")
        )
    ):
        if "statements" in inspection:
            lines = [
                _display(f"{s['kind']} {', '.join(s['relations'])}".strip())
                for s in inspection["statements"]
            ]
            if not inspection["complete"]:
                lines.append("The SQL could not be fully read.")
            rows.append(("Statements", shorten("\n".join(lines), 2900)))
            rows.extend(arguments)
        else:
            from preloop.services.code_call_profiles import (
                INCOMPLETE_CODE,
                request_label,
            )

            lines = [_display(request_label(r)) for r in inspection["requests"]]
            # Reserve the warning even in Mattermost's 1,500-unit field.
            warning = "" if inspection["complete"] else INCOMPLETE_CODE
            limit = 1499 - len(warning) if warning else 2900
            requests = shorten("\n".join(lines), limit)
            if warning:
                requests = f"{requests}\n{warning}" if requests else warning
            rows.append(("Requests", requests))
            rows.append(("Code", "hidden, open in Preloop"))
    else:
        rows.extend(arguments)
    return headline, [(label, value) for label, value in rows if value]


def recorded_member(name: str | None) -> str | None:
    """Read the display suffix of a recorded MCP label, never an identity proof."""
    from preloop.services.approval_attribution import shared_caller

    return (shared_caller(name) or "").partition(", signed in as ")[2] or None


def approval_context_for_request(
    request: models.ApprovalRequest,
    *,
    api_key_name: str | None = None,
    requester: str | None = None,
    slack: bool = False,
) -> tuple[str, list[tuple[str, str]]]:
    """Adapt a stored approval to the same builder used for API responses."""
    from preloop.services.approval_attribution import notification_caller
    from preloop.services.approval_edit import shown_changes
    from preloop.services.approval_review import policy_review

    caller = notification_caller(
        getattr(request, "managed_agent_name", None), requester
    )
    if (
        slack
        and caller
        and requester
        and caller != requester
        and ", signed in as " not in caller
    ):
        caller = f"{caller}, signed in as {requester}"
    if slack and caller:
        caller = chat_requester(caller)
    review = policy_review(request, caller=caller)
    if review:
        # A held-content question already starts with the recorded requester.
        return shorten(review.question, 500), [
            ("Rule", shorten(review.rule, 200)),
            ("Reason", shorten(review.reason, 300)),
        ]
    headline, rows = approval_context(
        tool_name=request.tool_name,
        agent_reasoning=getattr(request, "agent_reasoning", None),
        summary=getattr(request, "summary", None),
        rule_context=getattr(request, "rule_context", None),
        tool_args=request.tool_args,
        server_name=getattr(request, "server_name", None),
        agent_name=caller,
        api_key_name=api_key_name,
        argument_changes=shown_changes(request),
    )
    # Runner summaries put the caller in a separate row. Slack also sends
    # the headline on its own in notifications and decision forms.
    if slack and rows and rows[0][0] == "Asked by":
        headline = f"{rows[0][1]} · {headline}"
        rows = rows[1:]
    return headline, rows


def escape_chat_markdown(value: str) -> str:
    """Escape markup that could add links, blocks or mentions to a prompt."""
    return re.sub(r"([\\`<>\[\]*~])", lambda match: "\\" + match[0], value)


@dataclass(frozen=True)
class ApprovalArgument:
    """A redacted argument in decision order, before surface-specific layout."""

    name: str
    value: str
    compared: bool
    withheld: bool
    content: bool = False

    @property
    def shortened(self) -> bool:
        """Whether a short preview would omit part of the argument."""
        return (not self.content and len(self.value) > 300) or len(self.name) > 300


def call_title(tool: str) -> str:
    """Humanize simple identifiers without inferring an action from arguments."""
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*", tool):
        return "Review tool call"
    words = re.split("[_-]", tool)
    return " ".join(
        word.upper()
        if word in {"api", "sql", "http", "url", "mcp"}
        else word.capitalize()
        if index == 0
        else word
        for index, word in enumerate(words)
    )


def rule_reason(context: dict[str, Any]) -> str:
    """Skip unconditional matches and explanations that repeat the rule."""
    rule = str(context.get("rule_name") or "").strip().casefold()
    for key in ("explanation", "expression"):
        reason = str(context.get(key) or "").strip()
        if reason and reason.casefold() not in ("true", rule):
            return reason
    return ""


def formatted_argument(arg: ApprovalArgument) -> tuple[str, bool]:
    """Format the filtered preview, applying content masking to encoded JSON too."""
    value = arg.value
    if arg.content:
        return re.sub(r"<br\s*/?>", "\n", value, flags=re.I), True
    if value.lstrip().startswith(("{", "[")):
        try:
            parsed, end = json.JSONDecoder().raw_decode(value.lstrip())
            suffix = value.lstrip()[end:]
            if not suffix.strip() or suffix.startswith(" ("):
                safe = _hide_content(
                    redact_dict(redact_agent_config({"value": parsed}))["value"]
                )
                pretty = json.dumps(safe, ensure_ascii=False, indent=2)
                pretty.encode("utf-8")
                return pretty + suffix, True
        except (ValueError, RecursionError):
            # Incomplete JSON is still a literal argument.
            pass
    return value, bool(
        "\n" in value
        or re.search(
            r"(?:^|[_-])(command|cmd|bash|shell|script|query|sql|statement|source|code|python|javascript|snippet|argv)s?(?:$|[_-])",
            arg.name,
            re.IGNORECASE,
        )
    )


def _only_referenced(request: models.ApprovalRequest) -> bool:
    """Whether the stored arguments are masked or a reference."""
    context = request.rule_context or {}
    return bool(
        is_reference_record(request.tool_args)
        or context.get("reference_only")
        or context.get("tool_args_redacted")
    )


# Also guard credentials embedded in free text or a stringified argument.
_CREDENTIAL_NAME = re.compile(
    r"(?i)(?:^|[_-])(?:password|passwd|pwd|api[_-]?key|token|secret|"
    r"authorization|credentials?|cookie|private[_-]?key)(?:[_-]|$)"
)
_SECRET_TEXT = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:basic|bearer)\s+\S+|"
    r"(?:password|passwd|pwd|api[_-]?key|token|secret|authorization|"
    r"""credentials?|cookie|private[_-]?key)["']?\s*[:=]"""
)


def _scrub_content(value: Any) -> Any:
    """Filter embedded credentials before splitting text into provider blocks."""
    if isinstance(value, dict):
        return {
            redact_agent_config(key): REDACTED_STRING
            if _CREDENTIAL_NAME.search(key)
            else _scrub_content(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_scrub_content(item) for item in value]
    if isinstance(value, str) and (
        _SECRET_TEXT.search(value) or scrub_secrets(value) != value
    ):
        return REDACTED_STRING
    return value


def _expanded(key: str, original: Any, hidden: bool) -> str | None:
    """Expand actual content only, including content nested in encoded JSON."""
    if _CREDENTIAL_NAME.search(key):
        return REDACTED_STRING if hidden else None
    value = original
    if isinstance(original, str) and original.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(original)
        except (ValueError, RecursionError):
            pass
        else:
            filtered = _scrub_content(redact_dict(redact_agent_config(parsed)))
            hidden = hidden or _hide_content(filtered) != filtered
            if parsed != filtered:
                value = filtered
    if not hidden:
        return None
    safe = _scrub_content(value)
    return (
        safe
        if isinstance(safe, str)
        else json.dumps(safe, ensure_ascii=False, indent=2)
    )


def approval_arguments(
    request: models.ApprovalRequest, *, show_content: bool = False
) -> list[ApprovalArgument]:
    """Return literal, content-safe values with stored rule references first."""
    context = request.rule_context or {}
    if _only_referenced(request):
        return [ApprovalArgument("Arguments (reference only)", "", False, True)]
    args = omit_preloop_markers(request.tool_args or {})
    show_content = show_content and _shareable(request)
    redacted = redact_dict(redact_agent_config(args))
    safe = _hide_content(redacted)
    refs = context.get("referenced_args") or []
    amounts = dict(amount_phrases(request.tool_name, safe))
    targets = {
        "amount",
        "currency",
        "method",
        "path",
        "target",
        "resource",
        "id",
        "destination",
    }

    def order(name: str) -> int:
        return (
            refs.index(name)
            if name in refs
            else len(refs) + int(name.lower() not in targets and name not in amounts)
        )

    result = []
    for key in sorted(safe, key=order):
        value = safe[key]
        text = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        )
        original = redacted.get(key)
        content = _content_value(key, original)
        hidden = content or "hidden, open in Preloop" in text
        expanded = _expanded(key, original, hidden) if show_content else None
        if expanded is not None:
            masked = REDACTED_STRING in expanded or CONFIG_REDACTED in expanded
            result.append(ApprovalArgument(key, expanded, key in refs, masked, True))
            continue
        if content:
            text = ""
        else:
            for path, phrase in amounts.items():
                if path.split(".")[0] == key:
                    text += f" ({phrase})"
        result.append(ApprovalArgument(key, text, key in refs, hidden))
    if show_content and len(result) > 8:
        # Keep compared arguments first and reserve preview space for the body.
        result.sort(key=lambda arg: (not arg.compared, not arg.content))
    return result


def call_kept_back(request: models.ApprovalRequest) -> bool:
    """Whether the stored call is not what the agent sent.

    Masked and referenced values read the same in a push and on the request, so
    a phone cannot see from the text that something is missing.

    Args:
        request: A stored approval request.

    Returns:
        True when the server masked arguments, keeps only a reference, or holds
        the original for a policy decision.
    """
    args = request.tool_args or {}
    return bool(
        _only_referenced(request)
        or (request.rule_context or {}).get("has_held_content")
        or SEALED_ARGS_KEY in args
        or POLICY_HELD_ARGS_KEY in args
    )
