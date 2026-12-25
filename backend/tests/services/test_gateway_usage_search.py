"""Tests for gateway interaction search corpus helpers."""

import hashlib
from datetime import timedelta
from typing import Any, Optional
from unittest.mock import patch

import pytest

from preloop.config import settings
from preloop.models.crud import crud_api_usage, crud_gateway_usage_search_document
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.gateway_usage_search_document import (
    GatewayUsageSearchDocument,
)
from preloop.services.gateway_usage_search import GatewayUsageSearchService


def _usage(**meta_data: Any) -> ApiUsage:
    return ApiUsage(
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.25,
        provider_name="openai",
        model_alias="openai/gpt-5",
        meta_data=meta_data,
    )


def _text(
    request: Optional[dict[str, Any]],
    response: Optional[dict[str, Any]],
    **meta_data: Any,
) -> str:
    return GatewayUsageSearchService().build_searchable_text(
        usage=_usage(**meta_data), request_payload=request, response_payload=response
    )


def test_text_holds_content_fields_only() -> None:
    """Whitespace is normalized; metadata, tools and system text are left out."""
    text = _text(
        {
            "instructions": "system words",
            "input": "hello   world",
            "api_key": "sk-secret",
            "tools": [{"name": "unused", "description": "tool words"}],
            "temperature": 0.2,
        },
        {
            "id": "resp_1",
            "output_text": "done now",
            "output": [
                {"type": "reasoning", "encrypted_content": "gAAAA"},
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "done  now"}],
                },
                {
                    "type": "function_call",
                    "name": "shell",
                    "arguments": {"command": "ls", "api_key": "sk-secret"},
                },
            ],
            "usage": {"cost": 27.89, "attribution": {"items": {"item_1": 1}}},
        },
        requested_model="openai/gpt-5",
    )

    assert text.splitlines() == [
        "user: hello world",
        "assistant: done now",
        "tool_call: shell",
        "tool_call.api_key: [redacted]",
        "tool_call.command: ls",
    ]


@pytest.mark.parametrize(
    ("request_payload", "response_payload", "expected"),
    [
        pytest.param(
            {
                "messages": [
                    {"role": "system", "content": "system words"},
                    {"role": "user", "content": "old prompt"},
                    {"role": "assistant", "content": "old reply"},
                    {"role": "tool", "content": "new result"},
                    {"role": "user", "content": "new prompt"},
                ]
            },
            {
                "choices": [
                    {
                        "message": {
                            "content": "new reply",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "function": {"name": "shell", "arguments": "ls"},
                                }
                            ],
                        }
                    }
                ]
            },
            [
                "user: new prompt",
                "assistant: new reply",
                "tool_call: shell",
                "tool_call: ls",
                "tool_result: new result",
            ],
            id="chat",
        ),
        pytest.param(
            {
                "system": "system words",
                "messages": [
                    {"role": "user", "content": "old prompt"},
                    {"role": "assistant", "content": [{"type": "text", "text": "old"}]},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_1",
                                "content": [{"type": "text", "text": "new result"}],
                            },
                            {"type": "text", "text": "new prompt"},
                        ],
                    },
                    {"role": "assistant", "content": "prefill"},
                ],
            },
            {
                "content": [
                    {"type": "thinking", "thinking": "a thought", "signature": "sig"},
                    {"type": "redacted_thinking", "data": "cipher"},
                    {"type": "tool_use", "name": "shell", "input": {"command": "ls"}},
                ]
            },
            [
                "user: new prompt",
                "tool_call: shell",
                "tool_call.command: ls",
                "assistant: a thought",
                "tool_result: new result",
            ],
            id="anthropic",
        ),
        pytest.param(
            {
                "input": [
                    {"role": "user", "content": "old prompt"},
                    {"type": "reasoning", "encrypted_content": "gAAAA"},
                    {"type": "function_call", "name": "shell", "arguments": "old"},
                    {"type": "function_call_output", "output": "new result"},
                ]
            },
            None,
            ["tool_result: new result"],
            id="responses",
        ),
        pytest.param(
            {
                "contents": [
                    {"role": "user", "parts": [{"text": "old prompt"}]},
                    {"role": "model", "parts": [{"functionCall": {"name": "old"}}]},
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": "shell",
                                    "response": {"out": "new result"},
                                }
                            }
                        ],
                    },
                ]
            },
            {"candidates": [{"content": {"parts": [{"text": "new reply"}]}}]},
            ["assistant: new reply", "tool_result.out: new result"],
            id="gemini",
        ),
        pytest.param(
            {"input": ["first text", "second text"]},
            None,
            ["user: first text", "user: second text"],
            id="embeddings",
        ),
    ],
)
def test_text_holds_only_what_the_call_added(
    request: pytest.FixtureRequest,
    request_payload: dict[str, Any],
    response_payload: Optional[dict[str, Any]],
    expected: list[str],
) -> None:
    """Older turns, system prompts and ciphertext stay out, in every wire shape."""
    kind = request.node.callspec.id
    text = _text(request_payload, response_payload, endpoint_kind=kind)
    assert text.splitlines() == expected


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        pytest.param(
            {
                "output": [
                    {"type": "reasoning", "summary": [{"text": "a summary"}]},
                    {"type": "function_call", "name": "shell", "arguments": "ls"},
                ],
                "output_text": "final reply",
            },
            [
                "assistant: final reply",
                "tool_call: shell",
                "tool_call: ls",
                "assistant: a summary",
            ],
            id="reply only in output_text",
        ),
        pytest.param(
            {
                "output": [
                    {"type": "message", "content": [{"text": "one"}, {"text": "two"}]}
                ],
                "output_text": "onetwo",
            },
            ["assistant: one", "assistant: two"],
            id="output_text is a copy",
        ),
    ],
)
def test_the_reply_is_indexed_once(
    response: dict[str, Any], expected: list[str]
) -> None:
    """``output_text`` counts only when ``output`` has no message."""
    assert _text(None, response).splitlines() == expected


@pytest.mark.parametrize(
    "response",
    [
        {
            "output": [
                {"type": "reasoning", "summary": [{"text": "s " * 2_000}] * 3},
                {"type": "message", "content": [{"text": "replyword"}]},
            ]
        },
        {
            "content": [
                {"type": "thinking", "thinking": "t " * 2_000},
                {"type": "thinking", "thinking": "t " * 2_000},
                {"type": "text", "text": "replyword"},
            ]
        },
        {
            "choices": [
                {"message": {"reasoning_content": "t " * 9_000, "content": "replyword"}}
            ]
        },
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "t " * 2_000},
                            {"thought": True, "text": "t " * 2_000},
                            {"text": "replyword"},
                        ]
                    }
                }
            ]
        },
    ],
    ids=["responses", "anthropic", "chat", "gemini"],
)
def test_long_reasoning_does_not_push_out_the_reply(response: dict[str, Any]) -> None:
    """The reply survives next to a large tool result and long reasoning."""
    request = {"messages": [{"role": "tool", "content": "r " * 9_000}] * 4}
    assert "assistant: replyword" in _text(request, response)


def test_a_large_tool_result_does_not_push_out_the_prompt_or_the_reply() -> None:
    """The three groups share the ceiling, and the total never exceeds it."""
    text = _text(
        {
            "messages": [
                {"role": "user", "content": "promptword " + "p " * 5_000},
                *(
                    {"role": "tool", "content": f"resultword{i} " + "r " * 50_000}
                    for i in range(3)
                ),
            ]
        },
        {"choices": [{"message": {"content": "replyword"}}]},
    )

    assert GatewayUsageSearchService.MAX_TEXT_CHARS == 4000
    assert 3_900 < len(text) <= 4_000
    assert "promptword" in text
    assert "replyword" in text
    # The newest result is the one kept.
    assert "resultword2" in text


def test_index_interaction_upserts_gateway_search_document(db_session, test_user):
    """Indexing should create one corpus row per API usage and update in place."""
    usage = crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        meta_data={"requested_model": "openai/gpt-5", "endpoint_kind": "responses"},
    )

    service = GatewayUsageSearchService(db_session)
    created = service.index_interaction(
        usage=usage,
        request_payload={"input": "first prompt"},
        response_payload={"output_text": "first answer"},
    )

    assert isinstance(created, GatewayUsageSearchDocument)
    assert created.api_usage_id == usage.id
    assert created.meta_data == {
        "source": "gateway_interaction",
        "endpoint": "/openai/v1/responses",
        "method": "POST",
        "status_code": 200,
        "provider_name": "openai",
        "model_alias": "openai/gpt-5",
        "request_payload_present": True,
        "response_payload_present": True,
        "request_fingerprint": None,
        "gateway_attempt": None,
        "is_retry": None,
        "retry_of_api_usage_id": None,
        "error_detail": None,
        "upstream_request_id": None,
    }
    assert (
        created.content_hash
        == hashlib.sha256(created.searchable_text.encode("utf-8")).hexdigest()
    )
    assert (
        crud_gateway_usage_search_document.get_by_api_usage_id(
            db_session, api_usage_id=str(usage.id)
        ).id
        == created.id
    )
    original_hash = created.content_hash

    updated = service.index_interaction(
        usage=usage,
        request_payload={"input": "first prompt"},
        response_payload={"output_text": "updated answer"},
    )

    assert updated.id == created.id
    assert updated.content_hash != original_hash
    assert "updated answer" in updated.searchable_text


def test_auto_index_interaction_is_opt_in(db_session, test_user):
    """Automatic indexing should stay disabled until explicitly enabled."""
    usage = crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        model_alias="openai/gpt-5",
        provider_name="openai",
    )

    with patch.object(settings, "model_gateway_auto_index_interactions", False):
        indexed = GatewayUsageSearchService(db_session).auto_index_interaction(
            usage=usage,
            request_payload={"input": "hidden prompt"},
            response_payload={"output_text": "hidden answer"},
        )

    assert indexed is None
    assert (
        crud_gateway_usage_search_document.get_by_api_usage_id(
            db_session, api_usage_id=str(usage.id)
        )
        is None
    )


def test_auto_index_interaction_uses_metadata_only_when_capture_disabled(
    db_session, test_user
):
    """Auto-indexing should omit request/response bodies when content capture is off."""
    usage = crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        meta_data={
            "requested_model": "openai/gpt-5",
            "endpoint_kind": "responses",
            "gateway_provider": "preloop",
            "finish_reason": "stop",
        },
    )

    with (
        patch.object(settings, "model_gateway_auto_index_interactions", True),
        patch.object(settings, "model_gateway_capture_content", False),
    ):
        indexed = GatewayUsageSearchService(db_session).auto_index_interaction(
            usage=usage,
            request_payload={"input": "should not be indexed"},
            response_payload={"output_text": "should not be indexed either"},
        )

    assert indexed is not None
    assert "requested_model: openai/gpt-5" in indexed.searchable_text
    assert "should not be indexed" not in indexed.searchable_text
    assert indexed.meta_data["request_payload_present"] is False
    assert indexed.meta_data["response_payload_present"] is False


def test_auto_index_interaction_skips_failures_unless_explicitly_enabled(
    db_session, test_user
):
    """Failed interactions should require an explicit indexing opt-in."""
    usage = crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=429,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        meta_data={"error_detail": "Rate limit exceeded"},
    )

    service = GatewayUsageSearchService(db_session)
    with (
        patch.object(settings, "model_gateway_auto_index_interactions", True),
        patch.object(settings, "model_gateway_auto_index_failed_interactions", False),
        patch.object(settings, "model_gateway_capture_content", True),
    ):
        skipped = service.auto_index_interaction(
            usage=usage,
            request_payload={"input": "retry later"},
            response_payload=None,
        )

    assert skipped is None
    assert (
        crud_gateway_usage_search_document.get_by_api_usage_id(
            db_session, api_usage_id=str(usage.id)
        )
        is None
    )

    with (
        patch.object(settings, "model_gateway_auto_index_interactions", True),
        patch.object(settings, "model_gateway_auto_index_failed_interactions", True),
        patch.object(settings, "model_gateway_capture_content", True),
    ):
        indexed = service.auto_index_interaction(
            usage=usage,
            request_payload={"input": "retry later"},
            response_payload=None,
        )

    assert indexed is not None
    assert indexed.searchable_text.splitlines() == [
        "error_detail: Rate limit exceeded",
        "user: retry later",
    ]


def test_search_account_documents_matches_non_contiguous_terms(db_session, test_user):
    """Search should use token-aware matching instead of contiguous substring scans."""
    usage = crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        model_alias="openai/gpt-5",
        provider_name="openai",
    )
    service = GatewayUsageSearchService(db_session)
    service.index_interaction(
        usage=usage,
        request_payload={"input": "Please review the production rollback checklist"},
        response_payload={"output_text": "Checklist reviewed"},
    )

    results = crud_gateway_usage_search_document.search_account_documents(
        db_session,
        account_id=str(test_user.account_id),
        start_date=usage.timestamp - timedelta(days=1),
        end_date=usage.timestamp + timedelta(days=1),
        query="rollback production",
    )

    assert results["total"] == 1
    assert results["items"][0]["api_usage_id"] == str(usage.id)
