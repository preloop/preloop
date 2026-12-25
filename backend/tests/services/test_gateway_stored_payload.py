"""What is removed from a response before it is stored, per provider shape."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from preloop.services.gateway_stored_payload import stored_response


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(
            {
                "output": [
                    {"type": "reasoning", "summary": [], "encrypted_content": "abcd"},
                    {
                        "type": "function_call",
                        "arguments": {"signature": "mine", "encrypted_content": "x"},
                    },
                ],
                "usage": {"input_tokens": 1, "attribution": {"items": {"a": 1}}},
            },
            {
                "output": [
                    {"type": "reasoning", "summary": [], "encrypted_content_length": 4},
                    {
                        "type": "function_call",
                        "arguments": {"signature": "mine", "encrypted_content": "x"},
                    },
                ],
                "usage": {"input_tokens": 1},
            },
            id="responses",
        ),
        pytest.param(
            {
                "content": [
                    {"type": "thinking", "thinking": "why", "signature": "abc"},
                    {"type": "redacted_thinking", "data": "abcde"},
                    {"type": "text", "text": "reply"},
                    {"type": "tool_use", "input": {"data": "mine"}},
                ]
            },
            {
                "content": [
                    {"type": "thinking", "thinking": "why", "signature_length": 3},
                    {"type": "redacted_thinking", "data_length": 5},
                    {"type": "text", "text": "reply"},
                    {"type": "tool_use", "input": {"data": "mine"}},
                ]
            },
            id="anthropic",
        ),
        pytest.param(
            {
                "choices": [
                    {
                        "message": {
                            "content": "reply",
                            "reasoning_details": [
                                {"type": "reasoning.encrypted", "data": "abc"},
                                {
                                    "type": "reasoning.text",
                                    "text": "why",
                                    "signature": "ab",
                                },
                            ],
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "message": {
                            "content": "reply",
                            "reasoning_details": [
                                {"type": "reasoning.encrypted", "data_length": 3},
                                {
                                    "type": "reasoning.text",
                                    "text": "why",
                                    "signature_length": 2,
                                },
                            ],
                        }
                    }
                ]
            },
            id="chat",
        ),
        pytest.param(
            {
                "candidates": [
                    {"content": {"parts": [{"text": "hi", "thoughtSignature": "abc"}]}}
                ]
            },
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "hi", "thoughtSignature_length": 3}]
                        }
                    }
                ]
            },
            id="gemini",
        ),
    ],
)
def test_opaque_fields_become_lengths(
    payload: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Readable text and tool arguments stay; the caller's payload is unchanged."""
    original = deepcopy(payload)
    assert stored_response(payload) == expected
    assert payload == original


def test_missing_and_empty_responses_pass_through() -> None:
    """A call without a response body stays without one."""
    assert stored_response(None) is None
    assert stored_response({}) == {}
