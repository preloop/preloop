"""Operator notes against a harness that behaves like Claude Code.

Claude Code sends its whole history on every request and builds it from its
own transcript, so text the gateway adds to one outbound request is absent from
the next. Around the main conversation it also makes subagent, compaction,
title and web search requests under the same session header. The request shapes
here follow what Claude Code 2.1.358 sends to a loopback server.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any, Callable, Iterator
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints.anthropic_gateway import get_anthropic_gateway_auth_context
from preloop.models.crud import (
    crud_agent_control_command,
    crud_ai_model,
    crud_api_key,
    crud_managed_agent,
)
from preloop.models.models.agent_control_command import AgentControlCommand
from preloop.models.models.runtime_session import RuntimeSession
from preloop.models.models.user import User
from preloop.services import operator_notes
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService

ALIAS = "anthropic/claude-sonnet-4-5"
SESSION = "00000000-0000-4000-8000-0000000000c1"
CACHE = {"cache_control": {"type": "ephemeral"}}
COMPACT_PROMPT = (
    "Your task is to create a detailed summary of this conversation. This summary "
    "will be placed at the start of a continuing session."
)
MAIN_TOOLS = [
    {"name": name, "description": name, "input_schema": {"type": "object"}}
    for name in ("Agent", "Bash", "Edit", "Read")
]

Message = dict[str, Any]


def _sse(text: str) -> bytes:
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "content": [],
                "usage": {"input_tokens": 5, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    ]
    return b"".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events
    )


class ClaudeCode:
    """Replays one Claude Code conversation through the real gateway route."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.history: list[Message] = []
        self.sent: list[dict[str, Any]] = []
        self.fail_next = False
        self._calls = 0

    # --- the upstream provider ---

    def open_stream(
        self, *, body: dict[str, Any], **_: Any
    ) -> tuple[Any, httpx.Response]:
        self.sent.append(copy.deepcopy(body))
        if self.fail_next:
            self.fail_next = False
            raise ModelGatewayAPIError(
                provider="anthropic", status_code=529, message="Overloaded"
            )
        return None, httpx.Response(
            200,
            content=_sse("ok"),
            request=httpx.Request("POST", "https://provider.example.com"),
        )

    # --- the harness ---

    def _wire(self, messages: list[Message]) -> list[Message]:
        """Older turns as strings, the newest user turn as a cached block list."""
        wire = copy.deepcopy(messages)
        users = [i for i, m in enumerate(wire) if m["role"] == "user"]
        for position in users[-2:]:
            content = wire[position]["content"]
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
                wire[position]["content"] = content
            content[-1] = {**content[-1], **CACHE}
        return wire

    def post(
        self,
        messages: list[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        system: str = "You are an agent.",
        agent_id: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Send one request and return the body that went upstream."""
        billing = "x-anthropic-billing-header: cc_version=2.1.358; cc_entrypoint=cli;"
        headers = {
            "x-api-key": "ignored",
            "anthropic-version": "2023-06-01",
            "X-Claude-Code-Session-Id": SESSION,
        }
        if agent_id:
            headers["X-Claude-Code-Agent-Id"] = agent_id
            billing += " cc_is_subagent=true;"
        body: dict[str, Any] = {
            "model": ALIAS,
            "max_tokens": 256,
            "stream": True,
            "system": [
                {"type": "text", "text": billing},
                {"type": "text", "text": system, **CACHE},
            ],
            "messages": self._wire(messages),
            **extra,
        }
        if tools is not None:
            body["tools"] = tools
        response = self.client.post(
            "/anthropic/v1/messages", headers=headers, json=body
        )
        self.status = response.status_code
        return self.sent[-1]

    def turn(self, prompt: str | None = None) -> dict[str, Any]:
        """One main request: a typed prompt, or the last tool call's result."""
        if prompt is not None:
            self.history.append({"role": "user", "content": prompt})
        else:
            self._calls += 1
            call = f"toolu_{self._calls:02d}"
            self.history[-1]["content"] = [
                *self.history[-1]["content"],
                {"type": "tool_use", "id": call, "name": "Bash", "input": {}},
            ]
            self.history.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": call,
                            "content": "same output",
                        }
                    ],
                }
            )
        return self.main()

    def main(self) -> dict[str, Any]:
        """Send the main conversation as it stands and store the reply."""
        body = self.post(self.history, tools=MAIN_TOOLS)
        if self.status == 200:
            self.history.append(
                {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}
            )
        return body

    # --- requests that are not the main conversation ---

    def title(self) -> dict[str, Any]:
        return self.post(
            [{"role": "user", "content": "Write a title for this session"}],
            system="You write titles.",
        )

    def web_search(self) -> dict[str, Any]:
        return self.post(
            [
                {
                    "role": "user",
                    "content": "Perform a web search for the query: example",
                }
            ],
            tools=[{"type": "web_search_20250305", "name": "web_search"}],
        )

    def compact(self) -> dict[str, Any]:
        """Same tools and history as the main request; only the end differs."""
        return self.post(
            [*self.history, {"role": "user", "content": COMPACT_PROMPT}],
            tools=MAIN_TOOLS,
        )

    def subagent(self) -> dict[str, Any]:
        return self.post(
            [{"role": "user", "content": "Look at the tests."}],
            tools=MAIN_TOOLS,
            agent_id="a1e37403a36fc420c",
        )


SIDE_REQUESTS: dict[str, Callable[[ClaudeCode], dict[str, Any]]] = {
    "title": ClaudeCode.title,
    "web_search": ClaudeCode.web_search,
    "compaction": ClaudeCode.compact,
    "subagent": ClaudeCode.subagent,
}


@pytest.fixture
def harness(
    app: FastAPI, client: TestClient, db_session: Session, test_user: User
) -> Iterator[ClaudeCode]:
    crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Gateway model",
            "provider_name": "anthropic",
            "model_identifier": "claude-sonnet-4-5",
            "api_key": "provider-secret",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": ALIAS,
                    "provider_adapter": "preloop",
                }
            },
            "is_default": True,
        },
        account_id=test_user.account_id,
    )
    agent = crud_managed_agent.create_custom_agent(
        db_session,
        account_id=test_user.account_id,
        display_name="Worker",
        commit=True,
    )
    api_key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="claude_code Durable Credential",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={
            "managed_agent_id": str(agent.id),
            "runtime_principal": {
                "type": "claude_code",
                "id": "claude_code-000000000001",
                "name": "claude_code",
            },
        },
    )
    app.dependency_overrides[get_anthropic_gateway_auth_context] = lambda: (
        ModelGatewayAuthContext(token="t", user=test_user, api_key=api_key)
    )
    claude = ClaudeCode(client)
    claude.agent_id = agent.id  # type: ignore[attr-defined]
    with (
        patch.object(
            OpenAIGatewayService,
            "_anthropic_oauth_passthrough_token",
            return_value="token",
        ),
        patch.object(
            OpenAIGatewayService,
            "_open_anthropic_oauth_passthrough_stream",
            side_effect=claude.open_stream,
        ),
    ):
        yield claude


@pytest.fixture
def send(
    harness: ClaudeCode, db_session: Session, test_user: User
) -> Callable[..., AgentControlCommand]:
    """Send a note to the harness's session, or to its agent."""

    def _send(
        body: str = "Ship it behind a flag.", *, to_agent: bool = False
    ) -> AgentControlCommand:
        session = (
            db_session.query(RuntimeSession)
            .filter(RuntimeSession.session_source_id.endswith(f":{SESSION}"))
            .one()
        )
        note_id = uuid4().hex[:16]
        agent_id = harness.agent_id  # type: ignore[attr-defined]
        return crud_agent_control_command.create_note(
            db_session,
            account_id=test_user.account_id,
            managed_agent_id=agent_id,
            runtime_session_id=None if to_agent else session.id,
            note_id=note_id,
            body=body,
            envelope=operator_notes.build_note_envelope(
                note_id=note_id,
                body=body,
                runtime_session_id=None if to_agent else str(session.id),
                managed_agent_id=str(agent_id),
                author_user_id=None,
                author_display="Jane Doe",
                author_auth_method="jwt",
                created_at=datetime.now(UTC),
                expires_at=None,
            ),
            author_display="Jane Doe",
            author_auth_method="jwt",
            created_by_user_id=None,
            expires_at=None,
        )

    return _send


def _bare(messages: list[Message]) -> list[Message]:
    """Messages as the model reads them: block lists, no cache markers."""
    result = []
    for message in messages:
        content = message["content"]
        blocks = (
            [{"type": "text", "text": content}] if isinstance(content, str) else content
        )
        result.append(
            {
                "role": message["role"],
                "content": [
                    {k: v for k, v in block.items() if k != "cache_control"}
                    for block in blocks
                ],
            }
        )
    return result


def _carries(body: dict[str, Any], note: AgentControlCommand) -> int:
    return json.dumps(body["messages"]).count(f'<operator-note id=\\"{note.command_id}')


def _state(db_session: Session, note: AgentControlCommand) -> str:
    db_session.expire_all()
    return operator_notes.note_state(db_session.merge(note))


def test_a_note_stays_in_the_main_conversation(
    harness: ClaudeCode,
    send: Callable[..., AgentControlCommand],
    db_session: Session,
) -> None:
    """Every later main request still has the note, at the same place.

    The model answers the first request with the note in view. A harness that
    rebuilds history from its own transcript drops it from the second one, so
    the note was seen for a single call. The prefix must also be identical:
    a changed prefix misses the prompt cache and invalidates the thinking
    blocks the model produced after it.
    """
    harness.turn("Fix the flaky test.")
    note = send()

    first = harness.turn()
    assert _carries(first, note) == 1

    bodies = [first, harness.turn(), harness.turn("Now the docs."), harness.turn()]
    for earlier, later in zip(bodies, bodies[1:], strict=False):
        assert _carries(later, note) == 1
        prefix = _bare(earlier["messages"])
        assert _bare(later["messages"])[: len(prefix)] == prefix
    assert _state(db_session, note) == "delivered"
    assert operator_notes.delivery_request_kind(note) == "main_conversation"


@pytest.mark.parametrize("kind", SIDE_REQUESTS)
@pytest.mark.parametrize("to_agent", [False, True], ids=["session", "agent"])
def test_a_side_request_does_not_take_the_note(
    harness: ClaudeCode,
    send: Callable[..., AgentControlCommand],
    db_session: Session,
    kind: str,
    to_agent: bool,
) -> None:
    """Only the main conversation's next call delivers it."""
    harness.turn("Fix the flaky test.")
    note = send(to_agent=to_agent)

    side = SIDE_REQUESTS[kind](harness)

    assert _carries(side, note) == 0
    assert _state(db_session, note) == "pending"

    main = harness.turn()
    assert _carries(main, note) == 1
    assert _state(db_session, note) == "delivered"


def test_a_failed_upstream_call_leaves_the_note_pending(
    harness: ClaudeCode,
    send: Callable[..., AgentControlCommand],
    db_session: Session,
) -> None:
    """The provider refused the request, so no model read the note."""
    harness.turn("Fix the flaky test.")
    note = send()
    harness.fail_next = True

    harness.turn()

    assert harness.status == 529
    assert _state(db_session, note) == "pending"
    db_session.refresh(note)
    assert note.delivery_channel is None
    assert note.claimed_at is None

    assert _carries(harness.main(), note) == 1
    assert _state(db_session, note) == "delivered"


def test_a_note_never_follows_a_trailing_system_message(
    harness: ClaudeCode, send: Callable[..., AgentControlCommand]
) -> None:
    """A mid-conversation system message must stay last or precede a reply.

    Anthropic rejects a user turn placed after it, which would turn a pending
    note into a failed model call.
    """
    harness.turn("Fix the flaky test.")
    note = send()
    harness.history.append({"role": "user", "content": "Continue."})
    harness.history.append({"role": "system", "content": "Deferred tools changed."})

    first = harness.main()
    assert _carries(first, note) == 1
    assert [m["role"] for m in first["messages"][-2:]] == ["user", "system"]

    second = harness.turn()
    prefix = _bare(first["messages"])
    assert _bare(second["messages"])[: len(prefix)] == prefix


def test_compaction_reads_the_note_and_the_next_turn_gets_it_back(
    harness: ClaudeCode, send: Callable[..., AgentControlCommand]
) -> None:
    """The summary request sees the note; the shortened history gets it again."""
    harness.turn("Fix the flaky test.")
    note = send()
    harness.turn()

    assert _carries(harness.compact(), note) == 1

    harness.history = [{"role": "user", "content": "Summary of the work so far."}]
    first = harness.main()
    second = harness.turn()
    assert _carries(first, note) == 1
    assert _carries(second, note) == 1
    prefix = _bare(first["messages"])
    assert _bare(second["messages"])[: len(prefix)] == prefix


def test_a_continued_thread_is_not_sent_the_note_again(
    harness: ClaudeCode, send: Callable[..., AgentControlCommand]
) -> None:
    """The provider holds a thread's history, the note included."""
    harness.turn("Fix the flaky test.")
    note = send()
    thread = {"type": "continue", "previous_message_id": "msg_1"}

    first = harness.post([{"role": "user", "content": "Go on."}], thread=thread)
    second = harness.post([{"role": "user", "content": "And now?"}], thread=thread)

    assert _carries(first, note) == 1
    assert _carries(second, note) == 0


def test_a_client_disconnect_is_settled_by_the_next_request(
    harness: ClaudeCode,
    send: Callable[..., AgentControlCommand],
    db_session: Session,
) -> None:
    """Nobody knows what an interrupted reply contained, so nothing is claimed."""
    harness.turn("Fix the flaky test.")
    note = send()
    with patch.object(
        OpenAIGatewayService,
        "_settle_operator_notes",
        autospec=True,
        side_effect=lambda service, _status, real=(OpenAIGatewayService._settle_operator_notes): (
            real(service, 499)
        ),
    ):
        first = harness.turn()
    assert _carries(first, note) == 1
    assert _state(db_session, note) == "claimed"

    assert _carries(harness.turn(), note) == 1
    assert _state(db_session, note) == "delivered"
