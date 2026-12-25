"""Take a gateway call apart for storage and put it back together for readers.

A call used to carry its content up to four times on one activity or log row.
:func:`split_gateway_call` separates it into

* facts (tokens, cost, model, outcome, timing), which stay on the row,
* ``body``: what the call added to the request, and the response,
* shared context: tool definitions and system prompt, stored once per value,
* ``preview``: the capped transcript form that list pages show.

:func:`join_gateway_call` returns the payload readers know. When it has the
body it also undoes the preview caps, because every preview text is derived
from the body. All functions are pure; the database side is in
:mod:`preloop.models.crud.gateway_call_body`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional

from preloop.services.gateway_activity_body import (
    BODY_KEYS,
    COMPACTION_KEY,
    payload_bytes,
    truncate_middle,
)

#: Key on a facts row that points at the stored body.
BODY_REF_KEY = "body_ref"
#: Key in a stored body for a user prompt from before the messages the call
#: added, kept because no earlier call has it.
PROMPT_KEY = "earlier_prompt"
PREVIEW_KEYS = ("conversation_preview", "tools", "tool_activity")
#: Request fields moved to the shared context, by context kind.
CONTEXT_KEYS: dict[str, tuple[str, ...]] = {
    "tools": ("tools", "functions"),
    "system": ("system", "instructions"),
}

#: Longest text of one message on a list page.
PREVIEW_MESSAGE_CHARS = 2000
#: Preview, tool entries and tool activity of one call together.
PREVIEW_MAX_BYTES = 8192
#: What is kept of a user prompt that an earlier call already stored.
USER_EXCERPT_CHARS = 300
#: Longest prompt a turn list shows, plus one to tell that there is more.
_TYPED_TEXT_CHARS = 513

#: Characters per conversation message and per tool text, tried in order until
#: the preview fits. Tool text gives way first: a prompt or a reply is what a
#: person looks for in a list.
_LIMITS = (
    (PREVIEW_MESSAGE_CHARS, PREVIEW_MESSAGE_CHARS),
    (PREVIEW_MESSAGE_CHARS, 1000),
    (PREVIEW_MESSAGE_CHARS, 500),
    (PREVIEW_MESSAGE_CHARS, 250),
    (1000, 250),
    (500, 120),
    (250, 120),
)
_ENTRY_COUNTS = (64, 32, 16, 8, 4, 2, 1)
_MARKER_CHARS = 40
_CUT = re.compile(r"\[\.\.\. truncated \d+ chars \.\.\.\]")
_CAPPED = re.compile(r"\.\.\. \[truncated( \d+ bytes)?\]$")
_REMINDER_START, _REMINDER_END = "<system-reminder>", "</system-reminder>"


@dataclass(frozen=True)
class StoredCall:
    """One gateway call, taken apart."""

    facts: dict[str, Any]
    body: dict[str, Any]
    preview: dict[str, Any]
    #: Shared context by kind, for example ``{"tools": {"tools": [...]}}``.
    contexts: dict[str, dict[str, Any]] = field(default_factory=dict)
    has_request: bool = False
    has_tools: bool = False
    has_system: bool = False
    request_roles: list[str] = field(default_factory=list)


def context_sha256(body: Mapping[str, Any]) -> str:
    """Return the identity of a shared context value."""
    canonical = json.dumps(
        body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def has_content(payload: Any) -> bool:
    """Return True when ``payload`` still carries content of its own."""
    return isinstance(payload, dict) and any(key in payload for key in BODY_KEYS)


@dataclass(frozen=True)
class CallPrompt:
    """The last user message of a call's request."""

    message: dict[str, Any]
    #: True when the call only sent it again, before the messages it added.
    replayed: bool

    @property
    def sha256(self) -> str:
        """Return what identifies the prompt within its session or run."""
        value = [self.message["position"], self.message["text"]]
        return hashlib.sha256(json.dumps(value).encode("utf-8")).hexdigest()


def call_prompt(payload: Mapping[str, Any]) -> Optional[CallPrompt]:
    """Return the user prompt behind a slim payload, if it has one."""
    preview = payload.get("conversation_preview")
    if not isinstance(preview, dict) or not isinstance(preview.get("messages"), list):
        return None
    messages, start = _positioned(payload)
    message = _last_user(messages)
    if message is None:
        return None
    return CallPrompt(message, replayed=message["position"] < start)


def split_gateway_call(
    payload: Mapping[str, Any], *, keep_prompt: bool = False
) -> StoredCall:
    """Separate one slim gateway payload into its stored parts.

    Args:
        payload: A ``model_gateway_call`` payload, already reduced to what the
            call added and already masked. Not modified.
        keep_prompt: Store a replayed user prompt again, because no earlier
            call has it.

    Returns:
        The parts. ``facts`` holds none of the content keys.
    """
    facts = {key: value for key, value in payload.items() if key not in BODY_KEYS}
    body = {
        key: payload[key]
        for key in ("request", "response", "messages")
        if key in payload
    }
    prompt = call_prompt(payload) if keep_prompt else None
    if prompt is not None and prompt.replayed:
        body[PROMPT_KEY] = prompt.message
    contexts: dict[str, dict[str, Any]] = {}
    request = body.get("request")
    roles: set[str] = set()
    if isinstance(request, dict):
        roles = _roles(request)
        for kind, keys in CONTEXT_KEYS.items():
            shared = {key: request[key] for key in keys if request.get(key)}
            if shared:
                contexts[kind] = shared
                request = {k: v for k, v in request.items() if k not in shared}
        body["request"] = request
    if isinstance(payload.get("response"), dict):
        roles.add("assistant")
    original = payload.get("request")
    fields = original if isinstance(original, dict) else {}
    return StoredCall(
        facts=facts,
        body=body,
        preview=_capped_preview(payload, keep_prompt=keep_prompt),
        contexts=contexts,
        has_request=bool(fields) and not fields.get("omitted_for_size"),
        has_tools=any(key in fields for key in CONTEXT_KEYS["tools"]),
        has_system=any(key in fields for key in CONTEXT_KEYS["system"]),
        request_roles=sorted(roles),
    )


def join_gateway_call(
    facts: Mapping[str, Any],
    *,
    preview: Optional[Mapping[str, Any]] = None,
    body: Optional[Mapping[str, Any]] = None,
    contexts: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return the payload readers expect from its stored parts.

    Args:
        facts: Metadata of the activity or log row.
        preview: The stored preview, when it was read.
        body: The stored body, when it was read.
        contexts: Shared context values the request refers to.

    Returns:
        A new payload. Nothing in it is shared with the arguments' containers.
    """
    result = {key: value for key, value in facts.items() if key != BODY_REF_KEY}
    result.update(copy.deepcopy(dict(preview or {})))
    if body is not None:
        result.update(copy.deepcopy(dict(body)))
        if isinstance(result.get("request"), dict):
            for context in contexts:
                result["request"].update(copy.deepcopy(dict(context)))
        prompt = result.pop(PROMPT_KEY, None)
        if preview is not None:
            _undo_preview_caps(result, prompt=prompt)
    return result


def rebuilt_preview(
    preview: Mapping[str, Any],
    body: Optional[Mapping[str, Any]],
    contexts: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return ``preview`` with its shortened texts cut from ``body`` again."""
    payload = copy.deepcopy({**preview, **(body or {})})
    if isinstance(payload.get("request"), dict):
        for context in contexts:
            payload["request"].update(copy.deepcopy(dict(context)))
    prompt = payload.pop(PROMPT_KEY, None)
    _undo_preview_caps(payload, same_text=False, prompt=prompt)
    return _capped_preview(payload, keep_prompt=prompt is not None)


def last_user_excerpt(payload: Any) -> Optional[str]:
    """Return the start of the prompt behind a call, if an earlier call has it."""
    preview = payload.get("conversation_preview") if isinstance(payload, dict) else None
    metadata = preview.get("metadata") if isinstance(preview, dict) else None
    excerpt = metadata.get("last_user_excerpt") if isinstance(metadata, dict) else None
    return excerpt if isinstance(excerpt, str) and excerpt.strip() else None


def user_message_at(payload: Any, position: int) -> Optional[dict[str, Any]]:
    """Return the user message a payload stores at ``position``, if any."""
    for message in _messages(payload):
        if (
            message.get("position") == position
            and str(message.get("role") or "").lower() == "user"
            and message.get("source") != "response"
        ):
            return message
    return None


def restore_user_message(payload: dict[str, Any], message: Mapping[str, Any]) -> None:
    """Put the prompt behind a call back in front of its messages.

    Args:
        payload: A payload from :func:`join_gateway_call` that only has an
            excerpt of the prompt, changed in place.
        message: The prompt, from the call that stored it.
    """
    preview = payload["conversation_preview"]
    preview["messages"] = [dict(message), *preview["messages"]]
    metadata = preview["metadata"]
    metadata.pop("last_user_excerpt", None)
    metadata["history_window_elided_count"] = max(
        0, int(metadata.get("history_window_elided_count") or 0) - 1
    )


# -- writing ----------------------------------------------------------------


def _roles(request: Mapping[str, Any]) -> set[str]:
    roles: set[str] = set()
    for key in ("messages", "input"):
        items = request.get(key)
        if isinstance(items, str):
            roles.add("user")
        elif isinstance(items, list):
            roles.update(
                str(item["role"])
                for item in items
                if isinstance(item, dict) and item.get("role")
            )
    if "prompt" in request:
        roles.add("user")
    return roles


def _messages(payload: Any) -> list[dict[str, Any]]:
    preview = payload.get("conversation_preview") if isinstance(payload, dict) else None
    messages = preview.get("messages") if isinstance(preview, dict) else None
    if not isinstance(messages, list):
        return []
    return [message for message in messages if isinstance(message, dict)]


def _typed(text: str) -> str:
    """Return what a person wrote, without the reminders a harness adds."""
    kept, position = [], 0
    while (start := text.find(_REMINDER_START, position)) >= 0:
        end = text.find(_REMINDER_END, start)
        if end < 0:
            break
        kept.append(text[position:start])
        position = end + len(_REMINDER_END)
    return "".join([*kept, text[position:]]).strip()


def _excerpt(text: str) -> str:
    typed = _typed(text) or text.strip()
    if len(typed) <= USER_EXCERPT_CHARS:
        return typed
    # End at a word: half a value would escape a later redaction of the whole.
    start = typed[: USER_EXCERPT_CHARS + 1]
    if start[-1].isspace():
        return start.rstrip()
    words = start.split()
    if len(words) > 1:
        return start[: start.rindex(words[-1])].rstrip()
    # Not every script separates words.
    return "" if typed.isascii() else typed[:USER_EXCERPT_CHARS]


def _emitter() -> Any:
    from preloop.services.model_gateway_events import ModelGatewayEventEmitter

    # Only its payload readers are used; none of them touches the session.
    return ModelGatewayEventEmitter(None)  # type: ignore[arg-type]


def _rebuilt_messages(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Derive the preview messages again from the stored request and response.

    Request messages come before response messages, and the stored request is
    the end of the original one, so the original positions follow from the
    recorded message count.
    """
    preview = payload.get("conversation_preview")
    metadata = preview.get("metadata") if isinstance(preview, dict) else None
    total = (metadata or {}).get("request_message_count")
    request = payload.get("request")
    if not isinstance(total, int) or not isinstance(request, dict):
        return []
    if (metadata or {}).get("history_window_start"):
        # The system prompt is the first message, outside a later window.
        request = {k: v for k, v in request.items() if k not in CONTEXT_KEYS["system"]}
    emitter = _emitter()
    sent = emitter._extract_request_preview_messages(request)
    received = emitter._extract_response_preview_messages(payload.get("response"))
    return [
        {**message, "position": total - len(sent) + index}
        for index, message in enumerate([*sent, *received])
    ]


def _positioned(payload: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Return the preview messages with positions, and where the call's own start."""
    messages = [
        {**message, "position": message.get("position", index)}
        for index, message in enumerate(_messages(payload))
    ]
    metadata = payload["conversation_preview"].get("metadata") or {}
    start = metadata.get("history_window_start") or 0
    rebuilt = _rebuilt_messages(payload)
    if (
        start
        and rebuilt
        and "delta_messages_elided" not in (payload.get(COMPACTION_KEY) or {})
    ):
        start = max(start, rebuilt[0]["position"])
    return messages, start


def _last_user(messages: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    return next(
        (
            message
            for message in reversed(messages)
            if str(message.get("role") or "").lower() == "user"
            and message.get("source") != "response"
            and isinstance(message.get("text"), str)
            and message["text"].strip()
        ),
        None,
    )


def _without_replayed_prompt(
    payload: Mapping[str, Any], *, keep_prompt: bool
) -> dict[str, Any]:
    """Drop the last user prompt when an earlier call already stored it."""
    preview: dict[str, Any] = payload["conversation_preview"]
    if not isinstance(preview, dict) or not isinstance(preview.get("messages"), list):
        return preview
    metadata = dict(preview.get("metadata") or {})
    messages, start = _positioned(payload)
    last_user = _last_user(messages)
    kept = [
        message
        for message in messages
        if message["position"] >= start
        or message.get("source") == "response"
        or (keep_prompt and message is last_user)
    ]
    if last_user is not None:
        metadata["last_user_position"] = last_user["position"]
        if last_user not in kept:
            metadata["last_user_excerpt"] = _excerpt(last_user["text"])
    if len(kept) != len(messages):
        metadata["history_window_start"] = start
        metadata["history_window_elided_count"] = int(
            metadata.get("history_window_elided_count") or 0
        ) + (len(messages) - len(kept))
    return {**preview, "messages": kept, "metadata": metadata}


def _is_tool_output(message: Mapping[str, Any]) -> bool:
    return bool(message.get("tool_call_ids")) or "tool" in str(
        message.get("role") or ""
    )


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    keep = max(8, (limit - _MARKER_CHARS) // 2)
    return truncate_middle(text, head=keep, tail=keep)


def _cut_leaves(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return _cut(value, limit)
    if isinstance(value, dict):
        return {key: _cut_leaves(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        return [_cut_leaves(item, limit) for item in value]
    return value


def _cut_arguments(text: str, limit: int) -> str:
    """Shorten tool arguments but keep them valid JSON.

    The console reads the deciding argument (a path, a command) out of them,
    so the long values are cut and the short ones stay.
    """
    if len(text) <= limit:
        return text
    try:
        value = json.loads(text)
    except ValueError:
        return _cut(text, limit)
    indent = 2 if "\n" in text else None
    for leaf in (limit, limit // 2, limit // 4, limit // 8, 60):
        shorter = json.dumps(
            _cut_leaves(value, leaf), ensure_ascii=False, default=str, indent=indent
        )
        if len(shorter) <= limit:
            return shorter
    return _cut(text, limit)


def _shorten(
    entry: dict[str, Any], key: str, limit: int, cut: Callable[[str, int], str]
) -> dict[str, Any]:
    text = entry.get(key)
    shorter = cut(text, limit) if isinstance(text, str) else text
    if shorter == text:
        return entry
    return {**entry, key: shorter, "truncated": True}


def _shorten_message(
    message: dict[str, Any], *, talk: int, tool: int
) -> dict[str, Any]:
    text = message.get("text")
    result = _shorten(message, "text", tool if _is_tool_output(message) else talk, _cut)
    if result is not message and isinstance(text, str):
        result.setdefault("original_length", len(text))
        if "<system-reminder>" in text and (typed := _typed(text)):
            # The cut can remove the end of a reminder, after which the prompt
            # cannot be told apart from it.
            result["typed_text"] = typed[:_TYPED_TEXT_CHARS]
    return result


def _shorten_preview(
    preview: Mapping[str, Any], *, talk: int, tool: int, count: Optional[int] = None
) -> dict[str, Any]:
    """Return a copy with bounded texts and, with ``count``, fewer entries."""
    result = dict(preview)
    dropped = 0
    # In both lists the calls of this response come first.
    tools = preview.get("tools")
    if isinstance(tools, list):
        dropped += len(tools) - len(tools[:count])
        result["tools"] = [
            _shorten(
                entry,
                "text",
                tool,
                _cut_arguments if entry.get("kind") == "call" else _cut,
            )
            if isinstance(entry, dict)
            else entry
            for entry in tools[:count]
        ]
    activity = preview.get("tool_activity")
    if isinstance(activity, dict) and isinstance(activity.get("entries"), list):
        entries = activity["entries"]
        fewer = len(entries) - len(entries[:count])
        dropped += fewer
        result["tool_activity"] = {
            **activity,
            "entries": [
                _shorten(
                    _shorten(entry, "arguments", tool, _cut_arguments),
                    "result",
                    tool,
                    _cut,
                )
                if isinstance(entry, dict)
                else entry
                for entry in entries[:count]
            ],
        }
        if fewer:
            result["tool_activity"]["truncated"] = True
    conversation = preview.get("conversation_preview")
    if isinstance(conversation, dict) and isinstance(
        conversation.get("messages"), list
    ):
        messages = conversation["messages"]
        if count is not None:
            sent = [m for m in messages if m.get("source") != "response"]
            received = [m for m in messages if m.get("source") == "response"]
            newest = {id(m) for m in [*sent[-count:], *received[-count:]]}
            dropped += len(messages) - len(newest)
            messages = [m for m in messages if id(m) in newest]
        messages = [_shorten_message(m, talk=talk, tool=tool) for m in messages]
        metadata = dict(conversation.get("metadata") or {})
        if dropped:
            metadata["preview_elided_count"] = dropped
        if dropped or any(message.get("truncated") for message in messages):
            metadata["has_truncated_content"] = True
        result["conversation_preview"] = {
            **conversation,
            "messages": messages,
            "metadata": metadata,
        }
    return result


def _capped_preview(
    payload: Mapping[str, Any], *, keep_prompt: bool = False
) -> dict[str, Any]:
    preview = {key: payload[key] for key in PREVIEW_KEYS if key in payload}
    if "conversation_preview" in preview:
        preview["conversation_preview"] = _without_replayed_prompt(
            payload, keep_prompt=keep_prompt
        )
    # A missing list tells the console to look for tools in the request, which
    # list pages never return.
    if not isinstance(preview.get("tools"), list):
        preview["tools"] = []
    result = preview
    for talk, tool in _LIMITS:
        result = _shorten_preview(preview, talk=talk, tool=tool)
        if payload_bytes(result) <= PREVIEW_MAX_BYTES:
            return result
    talk, tool = _LIMITS[-1]
    for count in _ENTRY_COUNTS:
        result = _shorten_preview(preview, talk=talk, tool=tool, count=count)
        if payload_bytes(result) <= PREVIEW_MAX_BYTES:
            break
    return result


# -- reading ----------------------------------------------------------------


def _is_cut(value: Any) -> bool:
    return isinstance(value, str) and _CUT.search(value) is not None


def _starts_alike(cut_text: str, full: Any) -> bool:
    """Tell whether ``full`` is the text ``cut_text`` was made from."""
    match = _CUT.search(cut_text)
    head = cut_text[: match.start()].rstrip("\n") if match else cut_text
    return isinstance(full, str) and full.startswith(head)


def _undo_preview_caps(
    payload: dict[str, Any],
    *,
    same_text: bool = True,
    prompt: Optional[dict[str, Any]] = None,
) -> None:
    """Replace shortened preview texts with the ones the body still has.

    Args:
        payload: Preview and body in one payload, changed in place.
        same_text: Only take a text the shortened one was cut from. False
            after the body was rewritten.
        prompt: The user prompt that the body keeps beside its request.
    """
    conversation = payload.get("conversation_preview")
    metadata = conversation.get("metadata") if isinstance(conversation, dict) else None
    metadata = metadata if isinstance(metadata, dict) else {}
    elided = metadata.pop("preview_elided_count", 0)
    tools = payload.get("tools")
    tools = tools if isinstance(tools, list) else []
    activity = payload.get("tool_activity")
    entries = activity.get("entries") if isinstance(activity, dict) else None
    entries = entries if isinstance(entries, list) else []

    if isinstance(conversation, dict) and (
        elided or any(_is_cut(m.get("text")) for m in _messages(payload))
    ):
        conversation["messages"] = _restored_messages(
            payload, all_messages=bool(elided), same_text=same_text, prompt=prompt
        )
        metadata["has_truncated_content"] = any(
            message.get("truncated") for message in conversation["messages"]
        )
    cut_entries = [
        entry
        for entry in [*tools, *entries]
        if isinstance(entry, dict)
        and any(_is_cut(entry.get(key)) for key in ("text", "arguments", "result"))
    ]
    if not elided and not cut_entries:
        return
    emitter = _emitter()
    request, response = payload.get("request"), payload.get("response")
    payload["tools"] = _restored_entries(
        tools,
        emitter._extract_structured_tools(request, response),
        identity=("kind", "call_id"),
        texts=("text",),
        all_entries=bool(elided),
    )
    if isinstance(activity, dict):
        from preloop.config import settings
        from preloop.services.gateway_tool_activity import normalize_tool_activity

        rebuilt = normalize_tool_activity(
            request_payload=request,
            response_payload=response,
            capture_content=settings.model_gateway_capture_content,
            redact_text=emitter._redact_for_tool_activity,
        )
        activity["entries"] = _restored_entries(
            entries,
            (rebuilt or {}).get("entries", []),
            identity=("direction", "id"),
            texts=("arguments", "result"),
            all_entries=bool(elided),
        )
        if elided:
            activity["truncated"] = bool((rebuilt or {}).get("truncated"))


def _restored_messages(
    payload: Mapping[str, Any],
    *,
    all_messages: bool,
    same_text: bool,
    prompt: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    stored = _messages(payload)
    full = {
        (message["position"], message.get("role")): message
        for message in [*([prompt] if prompt else []), *_rebuilt_messages(payload)]
    }
    result = []
    for message in stored:
        text = message.get("text")
        source = full.pop((message.get("position"), message.get("role")), None)
        if (
            source is None
            or not isinstance(text, str)
            or not _is_cut(text)
            or (same_text and not _starts_alike(text, source["text"]))
        ):
            result.append(message)
            continue
        whole = {k: v for k, v in message.items() if k != "typed_text"}
        whole["text"] = source["text"]
        whole["truncated"] = bool(
            source.get("truncated") or _CUT.search(source["text"])
        ) or bool(_CAPPED.search(source["text"]))
        result.append(whole)
    if all_messages:
        result.extend(full.values())
        result.sort(key=lambda message: message.get("position", 0))
    return result


def _restored_entries(
    stored: list[Any],
    rebuilt: list[dict[str, Any]],
    *,
    identity: tuple[str, str],
    texts: tuple[str, ...],
    all_entries: bool,
) -> list[Any]:
    """Return ``stored`` with the texts of the matching ``rebuilt`` entries.

    Only texts are taken over. A stored result can carry the name of a tool
    that an earlier call declared, which the body alone does not tell.
    """
    full = {
        (entry[identity[0]], entry[identity[1]]): entry
        for entry in rebuilt
        if entry.get(identity[1])
    }

    def whole(entry: Any) -> Any:
        if not isinstance(entry, dict):
            return entry
        source = full.pop((entry.get(identity[0]), entry.get(identity[1])), None)
        if source is None or not any(_is_cut(entry.get(key)) for key in texts):
            return entry
        return {
            **entry,
            **{key: source.get(key) for key in texts},
            "truncated": bool(source.get("truncated")),
        }

    result = [whole(entry) for entry in stored]
    if all_entries:
        result.extend(full.values())
    return result
