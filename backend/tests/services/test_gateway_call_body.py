"""Splitting a gateway call for storage and putting it back together."""

import copy
import json
import time
from typing import Any

import pytest

from preloop.services.gateway_activity_body import payload_bytes, slim_gateway_payload
from preloop.services.gateway_call_body import (
    PREVIEW_MAX_BYTES,
    PREVIEW_MESSAGE_CHARS,
    _excerpt,
    _typed,
    has_content,
    join_gateway_call,
    last_user_excerpt,
    split_gateway_call,
)
from preloop.services.gateway_tool_activity import normalize_tool_activity
from preloop.services.model_gateway_events import ModelGatewayEventEmitter


def _payload(request: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    """Build a call the way the emitter does, without a usage row."""
    emitter = ModelGatewayEventEmitter(None)  # type: ignore[arg-type]
    return slim_gateway_payload(
        {
            "api_usage_id": "11111111-1111-4111-8111-111111111111",
            "model_alias": "example/model",
            "outcome": "success",
            "prompt_tokens": 12,
            "tools": emitter._extract_structured_tools(request, response),
            "tool_activity": normalize_tool_activity(
                request_payload=request,
                response_payload=response,
                capture_content=True,
                redact_text=emitter._redact_for_tool_activity,
            ),
            "conversation_preview": emitter._build_conversation_preview(
                request_payload=request, response_payload=response
            ),
            "request": request,
            "response": response,
        },
        max_bytes=0,
    )


def _join(call: Any, *, body: bool = True) -> dict[str, Any]:
    return join_gateway_call(
        {**call.facts, "body_ref": {"api_usage_id": "x"}},
        preview=call.preview,
        body=call.body if body else None,
        contexts=call.contexts.values(),
    )


CHAT = _payload(
    {
        "model": "m",
        "tools": [{"type": "function", "function": {"name": "read"}}],
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Read the file. " + "u" * 9000},
        ],
    },
    {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "Reading. " + "a" * 7000,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps(
                                    {"path": "src/app.py", "note": "n" * 700}
                                ),
                            },
                        }
                    ],
                }
            }
        ]
    },
)
ANTHROPIC = _payload(
    {
        "model": "m",
        "system": "You are an assistant.",
        "tools": [{"name": "bash", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": "Start."},
            {"role": "assistant", "content": [{"type": "text", "text": "Working."}]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": f"toolu_{index}",
                        "content": f"result {index} " + "r" * 5000,
                    }
                    for index in range(6)
                ],
            },
        ],
    },
    {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Done. " + "d" * 6000},
            {
                "type": "tool_use",
                "id": "toolu_new",
                "name": "bash",
                "input": {"command": "ls " + "x" * 6000},
            },
        ],
    },
)
RESPONSES = _payload(
    {
        "model": "m",
        "instructions": "Follow the plan.",
        "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "Go."}]},
            {
                "type": "function_call",
                "call_id": "c1",
                "name": "shell",
                "arguments": "{}",
            },
            {
                "type": "function_call_output",
                "call_id": "c1",
                "output": "o" * 12000,
            },
        ],
    },
    {
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Finished " * 800}],
            }
        ]
    },
)


@pytest.mark.parametrize("payload", [CHAT, ANTHROPIC, RESPONSES])
def test_full_read_returns_what_was_split(payload: dict[str, Any]) -> None:
    before = copy.deepcopy(payload)

    joined = _join(split_gateway_call(payload))

    assert payload == before
    expected = copy.deepcopy(payload)
    # The prompt of an earlier call is not stored again.
    preview = joined["conversation_preview"]
    position = preview["metadata"].pop("last_user_position", None)
    if preview["metadata"].pop("last_user_excerpt", None):
        messages = expected["conversation_preview"]["messages"]
        assert messages.pop(0)["position"] == position
        metadata = expected["conversation_preview"]["metadata"]
        metadata["history_window_elided_count"] += 1
        metadata["history_window_start"] = messages[0]["position"]
    # Positions are always stated in the stored form.
    for index, message in enumerate(expected["conversation_preview"]["messages"]):
        message.setdefault("position", index)
    assert joined == expected


@pytest.mark.parametrize("payload", [CHAT, ANTHROPIC, RESPONSES])
def test_preview_stays_within_its_caps(payload: dict[str, Any]) -> None:
    call = split_gateway_call(payload)

    assert payload_bytes(call.preview) <= PREVIEW_MAX_BYTES
    assert isinstance(call.preview["tools"], list)
    for message in call.preview["conversation_preview"]["messages"]:
        assert len(message["text"]) <= PREVIEW_MESSAGE_CHARS
        if message["truncated"]:
            assert "[... truncated " in message["text"]
            assert message["original_length"] > len(message["text"])
    for entry in call.preview["tools"]:
        if entry["kind"] == "call":
            json.loads(entry["text"])


def test_tools_and_system_are_shared_context() -> None:
    call = split_gateway_call(ANTHROPIC)

    assert set(call.contexts) == {"tools", "system"}
    assert "tools" not in call.body["request"]
    assert "system" not in call.body["request"]
    assert (call.has_request, call.has_tools, call.has_system) == (True, True, True)
    assert call.request_roles == ["assistant", "user"]
    assert not has_content(call.facts)


def test_older_prompt_becomes_an_excerpt() -> None:
    call = split_gateway_call(RESPONSES)
    preview = call.preview["conversation_preview"]

    assert all(message["text"] != "Go." for message in preview["messages"])
    assert last_user_excerpt(call.preview) == "Go."
    assert preview["metadata"]["last_user_position"] == 1


def test_typed_prompt_survives_a_cut_reminder() -> None:
    payload = _payload(
        {
            "model": "m",
            "messages": [
                {
                    "role": "user",
                    "content": "<system-reminder>"
                    + "r" * 8000
                    + "</system-reminder>\nFix the login page.",
                }
            ],
        },
        {"choices": []},
    )

    (message,) = split_gateway_call(payload).preview["conversation_preview"]["messages"]

    assert message["typed_text"] == "Fix the login page."
    joined = _join(split_gateway_call(payload))
    assert "typed_text" not in joined["conversation_preview"]["messages"][0]


def test_many_parallel_calls_still_fit() -> None:
    payload = _payload(
        {"model": "m", "messages": [{"role": "user", "content": "Go."}]},
        {
            "content": [
                {
                    "type": "tool_use",
                    "id": f"toolu_{index}",
                    "name": "bash",
                    "input": {"command": f"echo {index} " + "x" * 200},
                }
                for index in range(100)
            ]
        },
    )

    call = split_gateway_call(payload)

    assert payload_bytes(call.preview) <= PREVIEW_MAX_BYTES
    assert call.preview["conversation_preview"]["metadata"]["preview_elided_count"] > 0
    assert len(_join(call)["tools"]) == len(payload["tools"])


def test_no_content_leaves_an_empty_call_alone() -> None:
    assert not has_content({"api_usage_id": "x", "outcome": "error"})
    assert not has_content(None)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<system-reminder>a</system-reminder>Fix it.", "Fix it."),
        (
            "One <system-reminder>a</system-reminder>two"
            "<system-reminder>\nb\n</system-reminder> three",
            "One two three",
        ),
        ("Fix <system-reminder>left open", "Fix <system-reminder>left open"),
        ("</system-reminder> Fix it.", "</system-reminder> Fix it."),
    ],
)
def test_typed_text_leaves_out_whole_reminders(text: str, expected: str) -> None:
    assert _typed(text) == expected


def test_many_unclosed_reminders_are_read_once() -> None:
    text = "<system-reminder>" * 200_000
    started = time.perf_counter()
    assert _typed(text) == text
    assert time.perf_counter() - started < 1


def test_excerpt_ends_at_a_word() -> None:
    assert _excerpt("Fix it.") == "Fix it."
    assert _excerpt("ab " * 200) == ("ab " * 100).strip()
    cut = _excerpt("word " * 59 + "secret-value-that-goes-on")
    assert cut == ("word " * 59).strip()
    assert _excerpt("a" * 300 + " b") == "a" * 300
    assert _excerpt("a" * 5000) == ""
