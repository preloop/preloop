"""Which gateway requests are the main conversation, and where a note sits."""

from __future__ import annotations

from typing import Any

import pytest

from preloop.services import gateway_note_placement as placement

OWN_TOOL = {"name": "Bash", "input_schema": {"type": "object"}}


def _request(prompt: str = "Fix the test.", **extra: Any) -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": prompt}],
        "tools": [OWN_TOOL],
        **extra,
    }


def _classify(payload: dict[str, Any], **kwargs: Any) -> str:
    options = {"claude_code": True, "has_parent_session": False, **kwargs}
    return placement.classify_request(payload, **options)


@pytest.mark.parametrize(
    ("payload", "kind"),
    [
        (_request(), placement.KIND_MAIN),
        (_request(tools=[]), placement.KIND_SIDE),
        (_request(tools=[{"type": "web_search_20250305"}]), placement.KIND_SIDE),
        (
            _request("Your task is to create a detailed summary of this conversation."),
            placement.KIND_SIDE,
        ),
        (_request("[SUGGESTION MODE: suggest the next prompt]"), placement.KIND_SIDE),
        (
            _request("<system-reminder>This is a side question from the user."),
            placement.KIND_SIDE,
        ),
        # A tool result that quotes such a prompt is still a main turn.
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "t1",
                                "content": "[SUGGESTION MODE",
                            }
                        ],
                    }
                ],
                "tools": [OWN_TOOL],
            },
            placement.KIND_MAIN,
        ),
        # So is every tool turn after a prompt that reads like one.
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Your task is to create a detailed summary of X.",
                    },
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "t1", "name": "Bash"}],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "t1",
                                "content": "ok",
                            }
                        ],
                    },
                ],
                "tools": [OWN_TOOL],
            },
            placement.KIND_MAIN,
        ),
        # A continued thread sends neither tools nor system.
        (
            {
                "messages": [{"role": "user", "content": "Go on."}],
                "thread": {"type": "continue", "previous_message_id": "msg_1"},
            },
            placement.KIND_MAIN,
        ),
        # A subagent behind an explicit session header shares the parent's row.
        (
            _request(system=[{"type": "text", "text": "cc_is_subagent=true;"}]),
            placement.KIND_SIDE,
        ),
    ],
)
def test_claude_code_requests(payload: dict[str, Any], kind: str) -> None:
    assert _classify(payload) == kind


def test_a_child_session_is_a_subagent_for_every_harness() -> None:
    assert _classify(_request(), has_parent_session=True) == placement.KIND_SUBAGENT
    assert (
        _classify(_request(), claude_code=False, has_parent_session=True)
        == placement.KIND_SUBAGENT
    )


def test_other_clients_are_not_guessed_at() -> None:
    assert (
        _classify(_request(tools=[]), claude_code=False) == placement.KIND_UNCLASSIFIED
    )


def test_a_repeated_prompt_is_a_different_place() -> None:
    messages = [
        {"role": "user", "content": "continue"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [{"type": "text", "text": "continue"}]},
    ]
    first, second = placement.input_runs(messages)
    assert first.anchor != second.anchor
    assert first.anchor == placement.tail_anchor(messages[:1])


def test_a_conversation_that_ends_on_the_model_has_no_tail_place() -> None:
    messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "ok"},
    ]
    assert placement.tail_anchor(messages) is None


def test_an_empty_text_block_is_not_sent_next_to_the_note() -> None:
    """Anthropic rejects empty text blocks."""
    messages = [{"role": "user", "content": ""}]
    placement.insert_notes(
        messages,
        [(placement.input_runs(messages)[0], "note")],
        protocol=placement.PROTOCOL_ANTHROPIC,
    )
    assert messages[0]["content"] == [{"type": "text", "text": "note"}]
