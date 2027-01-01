"""Correct the arguments of a held call, then approve the corrected call.

A person who may decide a request can change its arguments first. What they
send is checked three times:

1. against the definition of the tool (:func:`checked_arguments`), when they
   approve;
2. against the rules, as a new call by the same caller (:func:`judge`), when
   they approve and again when the call runs;
3. against the version they saw, under the lock of the vote
   (``ApprovalService``).

Editing is closed unless the path that raised the request stamped
``edit_binding`` on it. The stamp says who called and how a corrected call can
run, so a path that never heard of corrections cannot run the wrong call: it
offers nothing. ``docs/architecture/approvals.md`` lists the paths.

``tool_args`` always holds what runs. ``argument_edits`` holds every
correction with both values, so the call the agent sent can be rebuilt with
:func:`original_arguments`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.utils.redaction import redact_dict
from preloop.utils.reserved_arguments import (
    argument_name_error,
    is_reserved_argument,
)
from preloop.utils.visible_text import visible_text

logger = logging.getLogger(__name__)

#: ``edit_binding["via"]``: Preloop runs the call.
VIA_MCP = "mcp"
#: The agent's own hook runs it with the input Preloop returns.
VIA_HOOK = "hook"
#: Claude Code's permission prompt tool, which takes an ``updatedInput``.
VIA_PROMPT = "prompt"

NOT_PENDING = "This request is already decided."
OWN_FORM = "This request has its own form, so its text cannot be changed here."
INCOMPLETE = (
    "Preloop does not hold the complete arguments of this call: some are "
    "redacted, shortened or withheld."
)
HIDDEN_VALUE = "One of the arguments is hidden because it can hold a secret."
CALLER_GONE = "The agent stopped waiting, so this call does not run any more."
NO_PATH = "This call was asked for in a way that cannot run changed arguments."
OTHER_SERVICE = "Another service decides this request."
NO_DEFINITION = (
    "The definition of this tool is not available, so a change cannot be checked."
)
HOOK_CANNOT = (
    "The agent runs this call itself, and its permission hook cannot replace "
    "the arguments."
)
FIXED_TOOL = "The agent does not accept changed input for this tool."
TOOL_SET = "This call came through a tool set, which runs only the original call."

#: Sources of a hold that keeps or runs the original call only.
_CLOSED_SOURCES = frozenset(
    {"upstream_scope_refusal", "sensitive_data_rule", "model_io_rule", "registry"}
)
#: Preloop tools that ask a person something or have a flow of their own.
_CLOSED_TOOLS = frozenset(
    {
        "ask_user",
        "request_approval",
        "send_note",
        "owner_consent",
        "desktop_control",
        "security_maintenance",
        "permission_prompt",
        "get_approval_status",
    }
)
#: Native tools whose content was hashed, or whose input the host ignores.
FIXED_NATIVE_TOOLS = frozenset(
    {
        "Agent",
        "AskUserQuestion",
        "EnterPlanMode",
        "ExitPlanMode",
        "PrivateReview",
        "Skill",
        "SlashCommand",
        "Task",
        "ToolSearch",
    }
)
#: Preloop's fields that the rules see next to a native call's arguments.
_RULE_FIELDS = ("_preloop_source", "_preloop_repository")
#: Largest whole number a browser reads without rounding it.
_SAFE_INTEGER = 2**53 - 1
#: How long one pattern of a tool's definition may take on one value.
_PATTERN_SECONDS = 0.2


class EditRefusedError(Exception):
    """A correction that cannot be applied. Nothing changed.

    Attributes:
        detail: The sentence for the person. Written for them, never taken
            from another exception.
        status: HTTP status for the person who sent it.
        code: Short machine reason.
        argument: The argument the message is about, when it is about one.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int = 422,
        code: str = "invalid_edit",
        argument: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.detail = message
        self.status = status
        self.code = code
        self.argument = argument


@dataclass(frozen=True)
class EditForm:
    """What a person can change, and in which form.

    Attributes:
        arguments: The current values, without Preloop's own fields.
        schema: JSON schema of the arguments, from the tool's definition or,
            for an agent's own tool, from the values it sent.
        fixed: Arguments that stay as they are, with the reason.
        native: Whether the agent runs the call itself.
    """

    arguments: dict[str, Any]
    schema: dict[str, Any]
    fixed: dict[str, str] = field(default_factory=dict)
    native: bool = False


@dataclass(frozen=True)
class Verdict:
    """What the rules say about the corrected call.

    Attributes:
        action: ``allow``, ``require_approval`` or ``deny``.
        reason: The rule, in words.
        workflow_id: Route the rule asks for.
        rule_context: Description of that rule, stored when the request moves.
    """

    action: str
    reason: str = ""
    workflow_id: Optional[uuid.UUID] = None
    rule_context: Optional[dict[str, Any]] = None


@dataclass(frozen=True)
class PreparedEdit:
    """A checked correction, applied only to the version it was made on.

    Attributes:
        version: The version the person saw.
        tool_args: The complete stored arguments after the correction.
        changes: One entry for each changed argument.
        summary: What the request asks now.
        moved_to: The other route the corrected call needs, if any.
        rule_context: Description of the rule behind that route.
    """

    version: int
    tool_args: dict[str, Any]
    changes: list[dict[str, Any]]
    summary: str
    moved_to: Optional[uuid.UUID] = None
    rule_context: Optional[dict[str, Any]] = None


# --- Reading a request ------------------------------------------------------


def edits_of(request: Any) -> list[dict[str, Any]]:
    """The corrections of a request, oldest first."""
    edits = getattr(request, "argument_edits", None)
    return [e for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []


def is_edited(request: Any) -> bool:
    """Whether a person changed the arguments of this request."""
    return bool(edits_of(request))


def original_arguments(request: Any) -> dict[str, Any]:
    """The stored arguments as the agent sent them, before any correction."""
    arguments = dict(getattr(request, "tool_args", None) or {})
    for edit in reversed(edits_of(request)):
        for change in edit.get("changes") or ():
            if "before" in change:
                arguments[change["name"]] = change["before"]
            else:
                arguments.pop(change["name"], None)
    return arguments


def total_changes(request: Any) -> list[dict[str, Any]]:
    """What differs between the agent's call and the current one.

    Returns:
        One entry for each argument with ``name``, and ``before`` and
        ``after`` where the argument exists. An argument that was changed and
        changed back is left out.
    """
    before = original_arguments(request)
    after = dict(getattr(request, "tool_args", None) or {})
    names = list(
        dict.fromkeys(
            change["name"]
            for edit in edits_of(request)
            for change in edit.get("changes") or ()
        )
    )
    return [change for name in names if (change := _change(name, before, after))]


def shown_changes(request: Any) -> list[dict[str, Any]]:
    """:func:`total_changes` with the redaction of the shown arguments."""
    return [_redacted(change) for change in total_changes(request)]


def shown_history(request: Any) -> list[dict[str, Any]]:
    """Every correction with who made it, when, and both redacted values."""
    return [
        {
            "version": number,
            "at": edit.get("at"),
            "by": edit.get("by"),
            "by_name": edit.get("by_name"),
            "channel": edit.get("channel"),
            "sent_to_other_approvers": bool(edit.get("moved_to")),
            "changes": [_redacted(c) for c in edit.get("changes") or ()],
        }
        for number, edit in enumerate(edits_of(request), start=1)
    ]


def _redacted(change: dict[str, Any]) -> dict[str, Any]:
    name = change["name"]
    return {
        "name": name,
        **{
            side: redact_dict({name: change.get(side)})[name]
            for side in ("before", "after")
        },
        "added": "before" not in change,
        "removed": "after" not in change,
    }


def changed_names(request: Any) -> list[str]:
    """Names of the changed arguments, safe to print."""
    return [visible_text(change["name"]) for change in total_changes(request)]


def told_agent(request: Any, who: Optional[str]) -> str:
    """The sentence an agent reads about a corrected call, or an empty string.

    Args:
        request: The decided request.
        who: The person who changed it, when their name may be shown.
    """
    changes = total_changes(request)
    if not changes:
        return ""
    parts = []
    for change in changes:
        name = visible_text(change["name"])
        if "after" not in change:
            parts.append(f"{name} was removed")
        else:
            value = redact_dict({change["name"]: change["after"]})[change["name"]]
            parts.append(f"{name} is now {json.dumps(value, ensure_ascii=False)}")
    return (
        f"{who or 'A person'} changed the arguments before approving: "
        + "; ".join(parts)
        + ". Only the changed call was approved. Your original call did not "
        "run and must not be sent again."
    )


def _same(left: Any, right: Any) -> bool:
    """JSON equality: ``1`` is not ``true``, and ``1`` is ``1.0``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_same, left, right))
    return type(left) is type(right) and left == right or _same_number(left, right)


def _same_number(left: Any, right: Any) -> bool:
    return (
        isinstance(left, (int, float))
        and isinstance(right, (int, float))
        and left == right
    )


def _change(
    name: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    if name in before and name in after and _same(before[name], after[name]):
        return None
    if name not in before and name not in after:
        return None
    change: dict[str, Any] = {"name": name}
    if name in before:
        change["before"] = before[name]
    if name in after:
        change["after"] = after[name]
    return change


# --- Whether editing is offered ---------------------------------------------


def not_offered(reason: str) -> dict[str, Any]:
    """A binding that says why a call of this path cannot be corrected."""
    return {"via": None, "reason": reason}


def edit_refusal(request: Any) -> Optional[str]:
    """Why this request cannot be corrected, or None when it can.

    Reads the request alone, so a list can call it for each row.

    Args:
        request: The approval request.

    Returns:
        A sentence for the person, or None.
    """
    if getattr(request, "status", None) != "pending":
        return NOT_PENDING
    context = getattr(request, "rule_context", None)
    context = context if isinstance(context, dict) else {}
    arguments = getattr(request, "tool_args", None)
    if (
        getattr(request, "item_kind", None) is not None
        or context.get("agent_plan")
        or getattr(request, "tool_name", None) in _CLOSED_TOOLS
    ):
        return OWN_FORM
    if (
        not isinstance(arguments, dict)
        or any(
            context.get(flag)
            for flag in ("tool_args_redacted", "reference_only", "has_held_content")
        )
        or context.get("source") in _CLOSED_SOURCES
        or context.get("registry_entry_id")
        or context.get("registry_approval_request_id")
    ):
        return INCOMPLETE
    if context.get("tool_set_caller"):
        return TOOL_SET
    if context.get("caller_stopped_at"):
        return CALLER_GONE
    if any(
        getattr(request, name, None)
        for name in ("external_handoff_state", "external_url", "external_reference")
    ):
        return OTHER_SERVICE
    binding = getattr(request, "edit_binding", None)
    if not isinstance(binding, dict) or binding.get("via") not in (
        VIA_MCP,
        VIA_HOOK,
        VIA_PROMPT,
    ):
        reason = binding.get("reason") if isinstance(binding, dict) else None
        return reason if isinstance(reason, str) and reason else NO_PATH
    if context.get("original_call_only"):
        return NO_PATH
    shown = current_arguments(request)
    if redact_dict(shown) != shown:
        return HIDDEN_VALUE
    return None


def current_arguments(request: Any) -> dict[str, Any]:
    """The arguments a person sees: stored ones without Preloop's fields.

    Empty optional values that Preloop filled in are left out too.
    """
    binding = getattr(request, "edit_binding", None) or {}
    hidden = set(binding.get("hidden") or ())
    return {
        name: value
        for name, value in (getattr(request, "tool_args", None) or {}).items()
        if not is_reserved_argument(name)
        and name not in hidden
        and not (binding.get("via") == VIA_MCP and value is None)
    }


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object" if isinstance(value, dict) else "null"


def _rounded_in_browser(value: Any) -> bool:
    """Whether a browser would change a number while reading this value."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) > _SAFE_INTEGER
    if isinstance(value, dict):
        return any(map(_rounded_in_browser, value.values()))
    return isinstance(value, list) and any(map(_rounded_in_browser, value))


def _definition(db: Session, request: Any) -> Optional[dict[str, Any]]:
    """The tool's own schema, read for the route the call was bound to."""
    binding = request.edit_binding or {}
    if binding.get("tool_source") == "builtin":
        from preloop.api.endpoints.tools import BUILTIN_TOOLS

        return next(
            (
                tool.get("schema")
                for tool in BUILTIN_TOOLS
                if tool["name"] == request.tool_name
            ),
            None,
        )
    from preloop.models.crud import access_samples, crud_mcp_server

    owners = crud_mcp_server.get_active_visible_for_tool(
        db, account_id=str(request.account_id), tool_name=request.tool_name
    )
    if not owners or str(owners[0][0].id) != str(binding.get("server_id")):
        return None
    owner = owners[0][0]
    return access_samples.tool_schema(
        db, owner.account_id, owner.id, str(binding.get("upstream_name"))
    )


def edit_form(db: Session, request: Any) -> EditForm:
    """Build the form for one request.

    Args:
        db: Sync session.
        request: The approval request.

    Returns:
        The current values and their schema.

    Raises:
        EditRefusedError: Editing is not offered; the message says why.
    """
    if refusal := edit_refusal(request):
        raise EditRefusedError(refusal, status=409, code="edit_not_offered")
    from preloop.services.external_approval import uses_external_link

    if uses_external_link(getattr(request, "approval_workflow", None)):
        raise EditRefusedError(OTHER_SERVICE, status=409, code="edit_not_offered")
    arguments = current_arguments(request)
    fixed = {
        name: "This number is too long to edit in a browser."
        for name, value in arguments.items()
        if _rounded_in_browser(value)
    }
    if request.edit_binding["via"] != VIA_MCP:
        for name in request.edit_binding.get("fixed") or ():
            if name in arguments:
                fixed[name] = "The agent sets this value itself."
        return EditForm(
            arguments,
            {
                "type": "object",
                "properties": {
                    name: {"type": _type_name(value)}
                    for name, value in arguments.items()
                },
                "required": list(arguments),
                "additionalProperties": False,
            },
            fixed,
            native=True,
        )
    schema = _definition(db, request)
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        raise EditRefusedError(NO_DEFINITION, status=409, code="edit_not_offered")
    properties = {
        name: value
        for name, value in schema["properties"].items()
        # Preloop adds the justification itself and never passes it on.
        if name != "justification" or name in arguments
    }
    required = [name for name in schema.get("required") or () if name in properties]
    return EditForm(
        arguments, {**schema, "properties": properties, "required": required}, fixed
    )


# --- Checking a correction --------------------------------------------------


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _unstorable(value: Any) -> Optional[str]:
    """Why a value cannot be kept exactly as it was sent, or None."""
    for text in _strings(value):
        if "\x00" in text:
            return "contains a null character"
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return "contains broken characters"
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return "is not a finite number"
        waiting.extend(
            item.values()
            if isinstance(item, dict)
            else item
            if isinstance(item, list)
            else ()
        )
    return None


def _same_shape(before: Any, after: Any) -> bool:
    """Whether a value kept its JSON types, for a tool without a definition."""
    if _type_name(before) != _type_name(after) or before is None:
        return False
    if isinstance(before, dict):
        return before.keys() == after.keys() and all(
            _same(value, after[key]) or _same_shape(value, after[key])
            for key, value in before.items()
        )
    if isinstance(before, list):
        return all(
            any(_same(item, old) or _same_shape(old, item) for old in before)
            for item in after
        )
    return True


def _found(pattern: str, text: str) -> bool:
    """Search with a time limit: the pattern comes from the tool's server."""
    import regex

    from jsonschema.exceptions import ValidationError

    try:
        return regex.search(pattern, text, timeout=_PATTERN_SECONDS) is not None
    except (TimeoutError, regex.error) as error:
        raise ValidationError("a pattern in the tool's definition failed") from error


def _pattern(validator: Any, pattern: Any, instance: Any, _schema: Any) -> Any:
    from jsonschema.exceptions import ValidationError

    if validator.is_type(instance, "string") and not _found(pattern, instance):
        yield ValidationError("does not have the required form")


def _pattern_properties(
    validator: Any, patterns: Any, instance: Any, _schema: Any
) -> Any:
    if not validator.is_type(instance, "object"):
        return
    for pattern, subschema in patterns.items():
        for name, value in instance.items():
            if _found(pattern, name):
                yield from validator.descend(value, subschema, path=name)


def _additional_properties(
    validator: Any, allowed: Any, instance: Any, schema: Any
) -> Any:
    from jsonschema.exceptions import ValidationError

    if not validator.is_type(instance, "object"):
        return
    for name, value in instance.items():
        if name in schema.get("properties", {}) or any(
            _found(pattern, name) for pattern in schema.get("patternProperties", {})
        ):
            continue
        if validator.is_type(allowed, "object"):
            yield from validator.descend(value, allowed, path=name)
        elif not allowed:
            yield ValidationError(f"has no field named {visible_text(name)}")


def _schema_error(schema: dict[str, Any], arguments: dict[str, Any]) -> Optional[Any]:
    """The first way the arguments break the tool's definition, or None."""
    from jsonschema import Draft202012Validator
    from jsonschema.validators import extend
    from referencing import Registry

    if "unevaluatedProperties" in json.dumps(schema):
        # This keyword searches with the patterns above, without a time limit.
        raise EditRefusedError(NO_DEFINITION, status=409, code="edit_not_offered")
    validator = extend(
        Draft202012Validator,
        {
            "pattern": _pattern,
            "patternProperties": _pattern_properties,
            "additionalProperties": _additional_properties,
        },
    )
    # The empty registry keeps a remote $ref from being fetched.
    return next(
        iter(validator(schema, registry=Registry()).iter_errors(arguments)), None
    )


def checked_arguments(
    form: EditForm, changes: Mapping[str, Any], removed: list[str]
) -> dict[str, Any]:
    """Apply a correction to the shown arguments and check the result.

    Args:
        form: The form of the request.
        changes: New values by argument name.
        removed: Arguments to leave out.

    Returns:
        The complete corrected arguments.

    Raises:
        EditRefusedError: The correction cannot be used; the message says why.
    """
    corrected = dict(form.arguments)
    known = form.schema["properties"]
    for name in [*changes, *removed]:
        shown = visible_text(str(name))[:60]
        if is_reserved_argument(name):
            raise EditRefusedError(f"{shown} is reserved for Preloop.", argument=name)
        if name not in known and name not in form.arguments:
            raise EditRefusedError(
                f"The tool has no argument named {shown}.", argument=name
            )
        if name in changes and name in removed:
            raise EditRefusedError(
                f"{shown} is both changed and removed.", argument=name
            )
        if name in form.fixed and not (
            name in changes and _same(changes[name], form.arguments.get(name))
        ):
            raise EditRefusedError(f"{shown}: {form.fixed[name]}", argument=name)
    for name, value in changes.items():
        if problem := _unstorable(value):
            raise EditRefusedError(f"{visible_text(name)} {problem}.", argument=name)
        corrected[name] = value
    for name in removed:
        corrected.pop(name, None)
    if error := argument_name_error(corrected):
        raise EditRefusedError(error)
    if redact_dict(corrected) != corrected:
        raise EditRefusedError(
            "Preloop would hide one of these values, so it could not show "
            "what runs. Leave names like password or token out."
        )
    if form.native:
        for name, value in form.arguments.items():
            if name not in corrected:
                raise EditRefusedError(
                    f"{visible_text(name)} cannot be removed.", argument=name
                )
            if not _same(value, corrected[name]) and not _same_shape(
                value, corrected[name]
            ):
                raise EditRefusedError(
                    f"{visible_text(name)} must keep the type and the fields the "
                    "agent sent.",
                    argument=name,
                )
        return corrected
    for name, value in changes.items():
        if value is None:
            raise EditRefusedError(
                f"{visible_text(name)} is empty. Remove it instead.", argument=name
            )
    try:
        error = _schema_error(form.schema, corrected)
    except EditRefusedError:
        raise
    except Exception as exc:  # noqa: BLE001 - an unusable definition checks nothing
        logger.warning("A tool definition could not be applied: %s", type(exc).__name__)
        raise EditRefusedError(
            NO_DEFINITION, status=409, code="edit_not_offered"
        ) from exc
    if error is not None:
        path = [str(part) for part in error.absolute_path]
        place = ".".join(visible_text(part)[:60] for part in path)
        text = visible_text(str(error.message))
        text = text if len(text) <= 300 else text[:297] + "..."
        raise EditRefusedError(
            f"{place}: {text}" if place else text,
            argument=path[0] if path else None,
        )
    return corrected


# --- The rules --------------------------------------------------------------


async def judge(db: AsyncSession, request: Any, tool_args: dict[str, Any]) -> Verdict:
    """Evaluate the rules for these arguments, as a new call by the same caller.

    Nothing is recorded: the call has not been made. An error is a denial.

    Args:
        db: Async session.
        request: The request, with its ``edit_binding``.
        tool_args: The complete stored arguments to judge.

    Returns:
        The verdict.
    """
    binding = request.edit_binding or {}
    try:
        if binding.get("via") == VIA_MCP:
            return await _judge_mcp(db, request, binding, tool_args)
        return await _judge_native(db, request, binding, tool_args)
    except Exception as exc:  # noqa: BLE001 - never run what could not be judged
        logger.error("A corrected call could not be judged: %s", type(exc).__name__)
        return Verdict("deny", "The rules for the changed call could not be checked")


async def _judge_mcp(
    db: AsyncSession, request: Any, binding: dict[str, Any], tool_args: dict[str, Any]
) -> Verdict:
    from preloop.services import dynamic_fastmcp as gateway
    from preloop.services.policy_evaluator import evaluate_policy_async

    account_id = str(request.account_id)
    subject = dict(binding.get("subject") or {})
    proxied = binding.get("tool_source") == "mcp"
    arguments = {k: v for k, v in tool_args.items() if v is not None}
    bindings: dict[str, Any] = {}
    config, detectors = await asyncio.to_thread(
        gateway._load_sensitive_data_policy, account_id
    )
    if config is not None:
        found = await asyncio.to_thread(
            gateway._evaluate_sensitive_tool_target,
            config=config,
            detector_config=detectors,
            target="tool.args",
            payload=arguments,
            tool_name=request.tool_name,
            server_name=binding.get("server_name"),
            managed_agent_id=subject.get("managed_agent_id"),
            runtime_session_id=subject.get("runtime_session_id"),
            account_id=account_id,
            user_id=binding.get("user_id"),
            correlation_id=None,
            record=False,
        )
        if found.action == "deny":
            return Verdict(
                "deny", gateway._sensitive_denial_text(found, where="tool arguments")
            )
        if found.action == "require_approval" or found.upstream_redaction_types(config):
            return Verdict(
                "deny",
                f"sensitive data rule '{found.rule_id}' applies to the changed call",
            )
        if found.scan is not None:
            bindings.update(found.bindings())
    if binding.get("grant") is not None:
        bindings["grant"] = binding["grant"]
    server_id = binding.get("server_id")
    decision = await evaluate_policy_async(
        db=db,
        tool_name=request.tool_name,
        tool_args=arguments,
        account_id=uuid.UUID(account_id),
        user_id=uuid.UUID(binding["user_id"]) if binding.get("user_id") else None,
        server_name=binding.get("server_name"),
        execution_id=request.execution_id,
        tool_source="mcp" if proxied else "builtin",
        mcp_server_id=uuid.UUID(server_id) if server_id else None,
        upstream_name=binding.get("upstream_name"),
        extra_bindings=bindings or None,
        subject_context=subject,
        record=False,
    )
    action, workflow_id, reason = decision
    context = getattr(decision, "rule_context", None)
    source = getattr(decision, "source", None)
    if source == "rule_evaluation_error":
        return Verdict("deny", reason or "A rule could not be evaluated")
    if action == "require_approval" and source == "registry":
        return Verdict("deny", "This tool is waiting for its own approval")
    ceiling = await asyncio.to_thread(
        gateway._shared_tool_ceiling,
        account_id,
        request.tool_name,
        arguments,
        subject.get("managed_agent_id"),
        is_proxied=proxied,
    )
    if ceiling == "deny":
        return Verdict("deny", "The rules of the tool's owner deny it")
    if action == "require_approval" or (
        ceiling == "require_approval" and action != "deny"
    ):
        if action != "require_approval":
            # A rule that already asks keeps the route it chose.
            workflow_id = None
            reason = "The tool's owner requires an approval"
        workflow_id = workflow_id or await asyncio.to_thread(
            gateway._resolve_approval_workflow_id, account_id, None
        )
        if not workflow_id:
            return Verdict("deny", "No approval route is configured for this rule")
        return Verdict(
            "require_approval",
            reason or "",
            uuid.UUID(str(workflow_id)),
            context if isinstance(context, dict) else None,
        )
    if action != "allow":
        return Verdict("deny", reason or "A rule denies it")
    return Verdict("allow", reason or "")


async def _judge_native(
    db: AsyncSession, request: Any, binding: dict[str, Any], tool_args: dict[str, Any]
) -> Verdict:
    from preloop.models.crud.tool_configuration import get_tool_config_by_id_async
    from preloop.services.agent_permission_service import (
        apply_native_access_rules,
        resolve_workflow,
    )
    from preloop.services.human_items import (
        SELF_ANSWER_DENIAL,
        self_answer_violation,
    )

    account_id = str(request.account_id)
    if self_answer_violation(
        request.tool_name,
        {k: v for k, v in tool_args.items() if not is_reserved_argument(k)},
    ):
        return Verdict("deny", SELF_ANSWER_DENIAL)
    config = await get_tool_config_by_id_async(
        db, id=request.tool_configuration_id, account_id=account_id
    )
    flow_id = binding.get("flow_id")
    execution_id = binding.get("flow_execution_id")
    user_id = binding.get("user_id")
    # The rules read the fields they read when the call was made.
    read = _RULE_FIELDS if binding.get("via") == VIA_HOOK else ()
    outcome = await apply_native_access_rules(
        db,
        config=config,
        tool_name=request.tool_name,
        tool_input={
            name: value
            for name, value in tool_args.items()
            if name in read or not is_reserved_argument(name)
        },
        account_id=account_id,
        user_id=uuid.UUID(user_id) if user_id else None,
        managed_agent_id=request.managed_agent_id,
        runtime_session_id=request.runtime_session_id,
        api_key_id=request.api_key_id,
        flow_id=uuid.UUID(flow_id) if flow_id else None,
        flow_execution_id=uuid.UUID(execution_id) if execution_id else None,
        managed_agent_name=request.managed_agent_name,
        record=False,
    )
    if outcome is not None:
        action, reason, workflow_id, context = outcome
        if action == "deny":
            return Verdict("deny", reason)
        if (context or {}).get("source") in _CLOSED_SOURCES:
            return Verdict("deny", "The changed call needs a separate approval")
        if action == "allow" or workflow_id is not None:
            return Verdict(action, reason, _uuid(workflow_id), context)
        reason_text = reason
    elif binding.get("unmatched") == "allow":
        return Verdict("allow")
    else:
        reason_text, context = "", None
    workflow = await resolve_workflow(
        db,
        account_id,
        None,
        managed_agent_id=request.managed_agent_id,
        flow_id=uuid.UUID(flow_id) if flow_id else None,
        create=False,
    )
    if workflow is None:
        return Verdict("allow")
    from preloop.services.member_asks import delivery

    workflow, context = await delivery(
        db, workflow, user_id, context, request.managed_agent_id
    )
    return Verdict("require_approval", reason_text, _uuid(workflow.id), context)


def _uuid(value: Any) -> Optional[uuid.UUID]:
    return None if value is None else uuid.UUID(str(value))


async def same_route(
    db: AsyncSession, request: Any, workflow_id: Optional[uuid.UUID]
) -> bool:
    """Whether an approval on this request is the one the rule asks for.

    A route with an AI review hands undecided requests to a route of people.
    The request then names that second route, and the rule the first.

    Args:
        db: Async session.
        request: The request.
        workflow_id: The route the rule names.

    Returns:
        True when the request already waits on, or was approved on, that route.
    """
    if workflow_id is None:
        return False
    if str(workflow_id) == str(request.approval_workflow_id):
        return True
    from preloop.models.crud.approval_workflow import get_approval_workflow_async

    named = await get_approval_workflow_async(
        db, workflow_id=workflow_id, account_id=str(request.account_id)
    )
    return (
        named is not None
        and named.approval_mode == "ai_driven"
        and named.escalation_workflow_id is not None
        and str(named.escalation_workflow_id) == str(request.approval_workflow_id)
    )


async def run_refusal(db: AsyncSession, request: Any) -> Optional[str]:
    """Why an approved, corrected call may not run now, or None.

    The rules can change between the approval and the run.

    Args:
        db: Async session.
        request: The approved request.

    Returns:
        The reason for the agent, or None.
    """
    if getattr(request, "status", None) != "approved" or not is_edited(request):
        return "Access denied: the changed call is not approved"
    binding = getattr(request, "edit_binding", None)
    if not isinstance(binding, dict) or not binding.get("via"):
        return "Access denied: this call cannot run with changed arguments"
    verdict = await judge(db, request, dict(request.tool_args or {}))
    if verdict.action == "deny":
        return f"Access denied: {verdict.reason or 'a rule denies the changed call'}"
    if verdict.action == "require_approval" and not await same_route(
        db, request, verdict.workflow_id
    ):
        return "Access denied: the changed call now needs a different approval"
    return None


async def prepare(
    db: AsyncSession,
    request: Any,
    *,
    version: int,
    changes: Mapping[str, Any],
    removed: list[str],
    stored: Any,
) -> Optional[PreparedEdit]:
    """Check a correction before the vote takes the lock.

    Args:
        db: Async session.
        request: The request as read now.
        version: The version the person saw.
        changes: New values by argument name.
        removed: Arguments to leave out.
        stored: ``async (tool_args) -> tool_args``: the copy the account's
            rules on stored data would keep.

    Returns:
        The correction, or None when it changes nothing.

    Raises:
        EditRefusedError: It cannot be applied; the message says why.
    """
    if version != len(edits_of(request)):
        raise EditRefusedError(
            stale_message(request), status=409, code="arguments_changed"
        )
    form = await db.run_sync(lambda session: edit_form(session, request))
    corrected = await asyncio.to_thread(checked_arguments, form, changes, removed)
    before = dict(request.tool_args or {})
    tool_args = {
        **{name: value for name, value in before.items() if name not in form.arguments},
        **corrected,
    }
    made = [
        change
        for name in dict.fromkeys([*changes, *removed])
        if (change := _change(name, before, tool_args))
    ]
    if not made:
        return None
    if await stored(tool_args) != tool_args:
        raise EditRefusedError(
            "A rule on stored data would hide one of these values, so Preloop "
            "could not keep what runs."
        )
    verdict = await judge(db, request, tool_args)
    if verdict.action == "deny":
        raise EditRefusedError(
            "The rules deny the changed call: "
            f"{(verdict.reason or 'no reason given').rstrip('.')}. Nothing was "
            "sent. Change it again, approve the original, or deny it.",
            code="denied_by_rule",
        )
    from preloop.services.approval_summary import fallback_approval_summary

    context = dict(request.rule_context or {})
    moved_to = None
    if verdict.action == "require_approval" and not await same_route(
        db, request, verdict.workflow_id
    ):
        from preloop.models.crud.approval_workflow import get_approval_workflow_async
        from preloop.services.external_approval import uses_external_link

        route = await get_approval_workflow_async(
            db, workflow_id=verdict.workflow_id, account_id=str(request.account_id)
        )
        if route is None:
            raise EditRefusedError(
                "The changed call needs an approval route that is gone."
            )
        if route.approval_mode == "ai_driven" or uses_external_link(route):
            raise EditRefusedError(
                f"The changed call needs the approval route {route.name}, which "
                "does not take over a waiting request. Deny this call and let "
                "the agent send the changed one.",
                code="other_route",
            )
        moved_to = route.id
        context = verdict.rule_context or {}
    return PreparedEdit(
        version=version,
        tool_args=tool_args,
        changes=made,
        summary=fallback_approval_summary(request.tool_name, tool_args, context),
        moved_to=moved_to,
        rule_context=verdict.rule_context if moved_to else None,
    )


#: ``rule_context`` keys that describe the rule, replaced when a call moves.
_RULE_KEYS = (
    "member_decision",
    "source",
    "rule_id",
    "rule_name",
    "expression",
    "expression_type",
    "priority",
    "explanation",
    "referenced_args",
    "also_matched_rule_ids",
    "tool_configuration_id",
    "detector_summary",
    "decision",
    "approval_behavior",
)


def apply(
    request: Any,
    prepared: PreparedEdit,
    *,
    user_id: uuid.UUID,
    user_name: str,
    channel: Optional[str],
    at: Optional[datetime] = None,
) -> dict[str, Any]:
    """Write a checked correction on the locked request.

    The votes start again: they were given for other arguments.

    Args:
        request: The locked, pending request at the version of the correction.
        prepared: The checked correction.
        user_id: Who made it.
        user_name: Their label.
        channel: Surface it came through.
        at: Override for tests.

    Returns:
        The stored edit.
    """
    edit: dict[str, Any] = {
        "at": (at or datetime.now(UTC)).isoformat(),
        "by": str(user_id),
        "by_name": user_name,
        "channel": channel,
        "route": str(request.approval_workflow_id),
        "votes_reset": len(request.responses or []),
        "changes": prepared.changes,
    }
    context = {
        key: value
        for key, value in (request.rule_context or {}).items()
        # These describe the text of the original arguments.
        if key not in ("sql_inspection", "code_inspection")
    }
    if prepared.moved_to is not None:
        edit["moved_to"] = str(prepared.moved_to)
        for key in _RULE_KEYS:
            context.pop(key, None)
        context.update(
            {
                key: value
                for key, value in (prepared.rule_context or {}).items()
                if key not in ("sql_profile", "code_profile")
            }
        )
        request.approval_workflow_id = prepared.moved_to
        request.escalation_triggered_at = None
        # Nobody on the new route has seen the call, so silence is no answer.
        request.timeout_decision = "decline"
    request.rule_context = context
    request.tool_args = prepared.tool_args
    request.summary = prepared.summary
    request.argument_edits = [*(request.argument_edits or []), edit]
    request.responses = []
    evidence = request.decision_evidence
    if isinstance(evidence, dict):
        # Earlier votes stay on record, and no longer count.
        kept = {
            **evidence,
            "votes": [
                {**vote, "superseded": True} for vote in evidence.get("votes") or ()
            ],
        }
        if prepared.moved_to is not None:
            kept.pop("rule", None)
        request.decision_evidence = kept
    return edit


def stale_message(request: Any) -> str:
    """What a person reads whose page showed other arguments."""
    edits = edits_of(request)
    if not edits:
        return "The arguments of this request changed. Reload it and look again."
    who = visible_text(str(edits[-1].get("by_name") or "Another approver"))
    names = ", ".join(changed_names(request)) or "nothing in the end"
    return (
        f"{who} changed the arguments of this request ({names}). "
        "Your decision was not sent. Look at the new values and decide again."
    )


def version_conflict(
    request: Any, version: Optional[int], voter: str, *, approving: bool
) -> Optional[str]:
    """Why an approval of this request does not count, or None.

    A client that knows about corrections names the version it showed. An
    older one does not: its first approval of a corrected request is refused
    once for each voter, with the change in the message, and the next counts.
    A decline always counts, whatever the person saw.

    Args:
        request: The locked request.
        version: The version the client showed, or None.
        voter: The voter as stored with votes.
        approving: Whether the vote approves.

    Returns:
        The message, or None. The caller commits: the message was given.
    """
    edits = edits_of(request)
    if not approving or (version is None and not edits) or version == len(edits):
        return None
    if version is None:
        told = edits[-1].get("told") or []
        if voter in told or edits[-1].get("by") == voter:
            return None
        request.argument_edits = [*edits[:-1], {**edits[-1], "told": [*told, voter]}]
    return stale_message(request)


# --- Running a corrected call -----------------------------------------------


@dataclass
class HeldCall:
    """The MCP call that may be held now, set around its execution.

    Only a gate about this very call can offer a correction, and only this
    call can run one. A gate outside of it finds nothing here.

    Attributes:
        tool_name: The name the client called.
        tool_source: ``mcp`` or ``builtin``.
        arguments: The call as the client sent it.
        declared: Properties of the tool's definition.
        binding: Who called and how, stored on the request.
        approved_request_id: Set when a corrected version was approved. The
            caller runs that one instead.
    """

    tool_name: str
    tool_source: str
    arguments: dict[str, Any]
    declared: Mapping[str, Any]
    binding: dict[str, Any]
    approved_request_id: Optional[str] = None

    def covers(
        self, tool_name: str, tool_source: str, arguments: Mapping[str, Any]
    ) -> bool:
        """Whether a gate asks about this call and nothing else."""
        return (
            tool_name == self.tool_name
            and tool_source == self.tool_source
            and matches_call(self.arguments, arguments, self.declared)
        )


@dataclass
class ChangedRun:
    """A corrected call that is being sent as a new call by the same caller.

    Every check of a new call applies. The one thing it brings along is the
    approval, which answers one gate, for these arguments, on this route.
    """

    request_id: uuid.UUID
    tool_name: str
    tool_source: str
    arguments: dict[str, Any]
    used: bool = False

    def answers(
        self,
        tool_name: str,
        tool_source: str,
        arguments: Mapping[str, Any],
        rule_source: Optional[str],
    ) -> bool:
        """Whether a gate asks about this run and was not answered before."""
        return (
            not self.used
            and tool_name == self.tool_name
            and tool_source == self.tool_source
            and rule_source not in _CLOSED_SOURCES
            and all(
                name in arguments and _same(value, arguments[name])
                for name, value in self.arguments.items()
            )
        )


held_call: ContextVar[Optional[HeldCall]] = ContextVar("held_call", default=None)
changed_run: ContextVar[Optional[ChangedRun]] = ContextVar("changed_run", default=None)


def hook_binding(
    *,
    tool_name: str,
    tool_input: Mapping[str, Any],
    stored: Mapping[str, Any],
    cwd: Optional[str],
    accepts_updated_input: bool,
    pre_tool_use: bool,
    flow_id: Any,
    flow_execution_id: Any,
    user_id: Any,
) -> dict[str, Any]:
    """The binding of a call that an agent's permission hook asks about.

    Args:
        tool_name: Native tool name.
        tool_input: The input as the hook reported it.
        stored: The arguments kept on the request, with the session directory.
        cwd: Directory of the session, stored next to the input.
        accepts_updated_input: The hook can replace the input of this call.
        pre_tool_use: Without a matching rule the call goes on by itself.
        flow_id: Flow whose settings apply.
        flow_execution_id: Execution of an unattended run.
        user_id: Owner of the credential.

    Returns:
        The binding for ``edit_binding``.
    """
    if tool_name in FIXED_NATIVE_TOOLS:
        return not_offered(FIXED_TOOL)
    if not accepts_updated_input:
        return not_offered(HOOK_CANNOT)
    # The stored name of each argument of the call that has another one.
    renamed = {}
    if cwd and "cwd" in tool_input:
        renamed["cwd"] = next(
            (
                name
                for name in stored
                if name.rstrip("_") == "tool_cwd" and name not in tool_input
            ),
            "cwd",
        )
    return {
        "via": VIA_HOOK,
        "renamed": renamed,
        "hidden": ["cwd"] if cwd else [],
        "unmatched": "allow" if pre_tool_use else "route",
        "flow_id": str(flow_id) if flow_id else None,
        "flow_execution_id": str(flow_execution_id) if flow_execution_id else None,
        "user_id": str(user_id) if user_id else None,
    }


async def hook_answer(
    db: AsyncSession,
    request: Any,
    tool_input: Optional[dict[str, Any]],
    *,
    accepts_updated_input: bool,
) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """What a hook gets for an approved, corrected call.

    Args:
        db: Async session.
        request: The approved request.
        tool_input: The input the hook reported now, or None when the hook
            asks about a call it is still holding.
        accepts_updated_input: The hook can replace the input of this call.

    Returns:
        A reason to deny the call, or the complete input it runs with.
    """
    if not accepts_updated_input:
        return (
            "Access denied: a person changed the arguments of this call, and this "
            "hook cannot replace them. The original call was not approved.",
            None,
        )
    if refusal := await run_refusal(db, request):
        return refusal, None
    changed = native_input(request, tool_input)
    if changed is None:
        return "Access denied: the approval is for other arguments", None
    return None, changed


def native_input(
    request: Any, tool_input: Optional[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """The complete input the agent has to run instead of its own.

    Args:
        request: The approved request.
        tool_input: The input the hook reported for this very call, or None to
            rebuild it from the request.

    Returns:
        The input, or None when it cannot be built from this call.
    """
    binding = getattr(request, "edit_binding", None)
    if not isinstance(binding, dict) or binding.get("via") not in (
        VIA_HOOK,
        VIA_PROMPT,
    ):
        return None
    stored = dict(request.tool_args or {})
    renamed = dict(binding.get("renamed") or {})
    before = original_arguments(request)
    kept_names = {
        **{
            name: name
            for name in stored
            if not is_reserved_argument(name)
            and name not in (binding.get("hidden") or ())
            and name not in renamed.values()
        },
        **renamed,
    }
    if tool_input is not None and (
        tool_input.keys() != kept_names.keys()
        or any(
            kept_names[name] not in before or not _same(before[kept_names[name]], value)
            for name, value in tool_input.items()
        )
    ):
        # Not the call that was corrected.
        return None
    if any(kept not in stored for kept in kept_names.values()):
        return None
    return {name: stored[kept] for name, kept in kept_names.items()}


def repeat_words(request: Any) -> str:
    """How an agent gets a corrected native call that waits for its repeat.

    Its hook swaps the input, so the agent has to send the call it made.
    """
    text = told_agent(request, None)
    if not text:
        return ""
    return (
        text.removesuffix("Your original call did not run and must not be sent again.")
        + "Your original call did not run. To run the changed one, make your "
        "original call once more, unchanged: Preloop replaces its arguments."
    )


def matches_call(
    outer: Mapping[str, Any], stored: Mapping[str, Any], declared: Mapping[str, Any]
) -> bool:
    """Whether the held arguments are the ones of the caller's call.

    A tool of Preloop's own can hold a gate about something else, or arguments
    under other names. Running those as the call would run something nobody
    saw. Values the tool filled in for itself are part of what is shown.

    Args:
        outer: Arguments as the client sent them.
        stored: Arguments given to the gate.
        declared: Properties of the tool's schema.

    Returns:
        True when the held arguments can be sent as a call of the tool.
    """
    return all(name in declared for name in stored) and all(
        name in stored and _same(value, stored[name])
        for name, value in outer.items()
        if value is not None
    )
