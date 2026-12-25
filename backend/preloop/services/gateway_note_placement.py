"""Where an operator note goes in a gateway request, and whether it may.

A harness rebuilds every request from its own transcript, so text the gateway
adds to one request is missing from the next. A note therefore has to be put
back on each later request of the same conversation, and at the same place: the
model's reasoning and the provider's prompt cache are both tied to the exact
messages before them.

Nothing here reads or writes the store. :mod:`preloop.services.operator_notes`
decides which notes travel and keeps their anchors.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

#: The conversation the harness's user is steering.
KIND_MAIN = "main_conversation"
#: A subagent keyed on a runtime session of its own.
KIND_SUBAGENT = "subagent"
#: A title, summary, search or similar call whose reply is not a turn.
KIND_SIDE = "side_request"
#: A client that does not say which conversation a request belongs to.
KIND_UNCLASSIFIED = "unclassified"

PROTOCOL_ANTHROPIC = "anthropic"

#: Claude Code marks a subagent's requests in its billing system block, also
#: when an explicit session header hides the agent id header.
_SUBAGENT_BILLING_MARK = "cc_is_subagent=true"

#: Claude Code requests that reuse the main conversation's tools and history
#: and differ only in this last instruction.
_FORK_PROMPTS = (
    "Your task is to create a detailed summary of",
    "[SUGGESTION MODE",
    "This is a side question from the user",
    "The user stepped away and is coming back. Recap",
    "Describe your most recent action in 3-5 words",
)
#: How far into the last instruction a fork prompt is looked for. Some come
#: after a short preamble.
_FORK_PROMPT_WINDOW = 600


@dataclass(frozen=True)
class InputRun:
    """Consecutive messages the model has not answered yet, as one place.

    Attributes:
        start: Index of the first message.
        end: Index just past the last message.
        anchor: Name of the place, stable across requests that repeat it, or
            ``None`` when the messages have nothing to name it by.
    """

    start: int
    end: int
    anchor: Optional[str]


def _blocks(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [block for block in content if isinstance(block, dict)]
    return []


def _is_model_output(message: Any) -> bool:
    """Whether the model wrote this item, in a chat or a Responses list."""
    if not isinstance(message, dict):
        return False
    if message.get("role") is not None:
        return message.get("role") == "assistant"
    kind = str(message.get("type") or "")
    return kind == "reasoning" or kind.endswith("_call")


def _tool_result_id(message: Dict[str, Any]) -> Optional[str]:
    """The last tool call this message answers, in any supported shape."""
    for block in reversed(_blocks(message)):
        if block.get("type") == "tool_result" and block.get("tool_use_id"):
            return str(block["tool_use_id"])
    if message.get("role") == "tool" and message.get("tool_call_id"):
        return str(message["tool_call_id"])
    if str(message.get("type") or "").endswith("_output") and message.get("call_id"):
        return str(message["call_id"])
    return None


def _last_user_text(messages: Sequence[Any]) -> Optional[str]:
    """The last non-empty text in these messages that is not a system one."""
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") in (
            "system",
            "developer",
        ):
            continue
        for block in reversed(_blocks(message)):
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                return text
    return None


def _anchor(messages: Sequence[Any]) -> Optional[str]:
    """Name a run by its last tool result, else by its last user text."""
    for message in reversed(messages):
        if isinstance(message, dict) and (call := _tool_result_id(message)):
            return f"tool:{call}"
    text = _last_user_text(messages)
    if text is None:
        return None
    return f"text:{hashlib.sha256(text.strip().encode()).hexdigest()[:32]}"


def input_runs(messages: Sequence[Any]) -> List[InputRun]:
    """Split a conversation into the places a note can sit.

    The same words can be typed twice, so an anchor carries how many earlier
    runs had the same name.
    """
    runs: List[InputRun] = []
    seen: Counter[str] = Counter()
    start = 0
    for index in range(len(messages) + 1):
        if index < len(messages) and not _is_model_output(messages[index]):
            continue
        if index > start:
            name = _anchor(messages[start:index])
            if name is not None:
                seen[name] += 1
                name = f"{name}#{seen[name]}"
            runs.append(InputRun(start, index, name))
        start = index + 1
    return runs


def tail_anchor(messages: Sequence[Any]) -> Optional[str]:
    """Name the place at the end of the conversation, if it has a name."""
    runs = input_runs(messages)
    return runs[-1].anchor if runs and runs[-1].end == len(messages) else None


def continues_stored_history(payload: Dict[str, Any]) -> bool:
    """Whether the provider holds the earlier turns, any note included."""
    if payload.get("previous_response_id"):
        return True
    thread = payload.get("thread")
    return isinstance(thread, dict) and thread.get("type") == "continue"


def has_tools(payload: Dict[str, Any]) -> bool:
    """Whether the request offers any tool."""
    return bool(payload.get("tools"))


def classify_request(
    payload: Dict[str, Any], *, claude_code: bool, has_parent_session: bool
) -> str:
    """Say which conversation a request belongs to.

    Args:
        payload: The client's request body.
        claude_code: The client identified itself as Claude Code.
        has_parent_session: The harness named the session that spawned this
            one, so the request has a runtime session of its own.

    Returns:
        One of the ``KIND_*`` values. A subagent that shares its parent's
        runtime session is a side request: a note to that session is meant for
        the parent.
    """
    if has_parent_session:
        return KIND_SUBAGENT
    if not claude_code:
        return KIND_UNCLASSIFIED
    system = payload.get("system")
    if any(
        _SUBAGENT_BILLING_MARK in str(block.get("text") or "")[:_FORK_PROMPT_WINDOW]
        for block in _blocks({"content": system})
    ):
        return KIND_SIDE
    # Only the unanswered end: an earlier turn may well ask for a summary.
    raw = payload.get("messages")
    messages: List[Any] = raw if isinstance(raw, list) else []
    runs = input_runs(messages)
    prompt = _last_user_text(messages[runs[-1].start :]) if runs else None
    if prompt and any(mark in prompt[:_FORK_PROMPT_WINDOW] for mark in _FORK_PROMPTS):
        return KIND_SIDE
    if continues_stored_history(payload):
        # A continued thread leaves its tools out.
        return KIND_MAIN
    # The main conversation always offers the harness's own tools. A title has
    # none, and a web search only the provider's.
    tools = payload.get("tools")
    offers_own_tool = isinstance(tools, list) and any(
        isinstance(tool, dict) and "input_schema" in tool for tool in tools
    )
    return KIND_MAIN if offers_own_tool else KIND_SIDE


def _insert_into_user_turn(
    messages: List[Dict[str, Any]], run: InputRun, text: str, *, as_blocks: bool
) -> None:
    """Add the text to the run's last user message, or as a new one.

    A ``system`` message in the run stays after the note: Anthropic accepts
    one only at the end of the request or right before a reply.
    """
    for message in reversed(messages[run.start : run.end]):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and not as_blocks:
            message["content"] = f"{content}\n\n{text}" if content else text
        else:
            # Always a separate block. Claude Code sends one message as a block
            # list while it is new and as a plain string later, and the note
            # must read the same in both.
            message["content"] = [
                *(b for b in _blocks(message) if b != {"type": "text", "text": ""}),
                {"type": "text", "text": text},
            ]
        return
    messages.insert(run.end, {"role": "user", "content": [_text_block(text)]})


def _text_block(text: str) -> Dict[str, Any]:
    return {"type": "text", "text": text}


def insert_notes(
    messages: List[Dict[str, Any]],
    placed: Sequence[tuple[Optional[InputRun], str]],
    *,
    protocol: str,
    responses_input: bool = False,
    as_blocks: bool = True,
) -> None:
    """Write rendered notes into one message list, in place.

    Args:
        messages: The list to change.
        placed: Each text with its run, or ``None`` for the end of the
            conversation. Texts for one place keep the given order.
        protocol: Wire protocol of the request.
        responses_input: The list is a Responses ``input`` array.
        as_blocks: The list goes upstream in Anthropic's own shape, not the
            normalized chat one.
    """
    tail = InputRun(len(messages), len(messages), None)
    by_run: Dict[InputRun, List[str]] = {}
    for run, text in placed:
        by_run.setdefault(run or tail, []).append(text)
    # From the back, so an insertion never moves a run still to be written.
    for run in sorted(by_run, key=lambda item: item.end, reverse=True):
        end = run.end
        for text in by_run[run]:
            if protocol == PROTOCOL_ANTHROPIC:
                before = len(messages)
                _insert_into_user_turn(
                    messages, InputRun(run.start, end, None), text, as_blocks=as_blocks
                )
                end += len(messages) - before
                continue
            content: Any = (
                [{"type": "input_text", "text": text}] if responses_input else text
            )
            messages.insert(end, {"role": "user", "content": content})
            end += 1
