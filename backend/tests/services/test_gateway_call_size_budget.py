"""What one gateway call may add to the database, over every table.

Two synthetic sessions go through the real recording path. The test counts
the uncompressed bytes of every text and JSON column the calls wrote, prints
them per table, and fails when a call costs more than the budget, when the
cost grows with the session, or when a table nobody listed here is written.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import ARRAY, JSON, String, event, text
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_gateway_call_body,
    crud_gateway_usage_search_document,
    crud_runtime_session,
    crud_session_search_document,
)
from preloop.models.models.base import Base
from preloop.services.gateway_usage_index_queue import get_gateway_usage_index_queue
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService

#: Mean uncompressed bytes one call may add, over both sessions. Lower it when
#: storage improves; raising it means every gateway call costs more disk, for
#: every deployment.
BUDGET_BYTES_PER_CALL = 35_000
#: Call 40 may write at most this much more than call 5. Replayed history
#: fails here first, whatever the field that carries it is called.
MAX_SESSION_GROWTH = 1.5
CALLS = 40

#: Tables a gateway call may write. Adding one is a decision about storage:
#: say in the PR what it holds that the others do not.
CALL_TABLES = frozenset(
    {
        "api_usage",
        "audit_log",
        "audit_outbox",
        "budget_spend_activities",
        "gateway_call_body",
        "gateway_request_context",
        "gateway_usage_search_document",
        "runtime_session",
        "runtime_session_activity",
        "session_search_document",
    }
)
#: Tables keyed by gateway call, whether or not this path writes them.
KEYED_BY_CALL = frozenset({"gateway_call_body", "gateway_usage_search_document"})

_WRITE = re.compile(r'^\s*(?:INSERT INTO|UPDATE)\s+"?(\w+)"?', re.IGNORECASE)
_WORDS = [
    f"{a}{b}"
    for a in ("lor", "ven", "mar", "tel", "quin", "dor", "sab", "fen")
    for b in ("a", "eth", "ix", "ona", "um", "ery", "ist", "olo")
]


def _prose(rng: random.Random, size: int) -> str:
    """Return ``size`` characters of varied synthetic text."""
    words: list[str] = []
    length = 0
    while length < size:
        words.append(rng.choice(_WORDS))
        length += len(words[-1]) + 1
    return " ".join(words)[:size]


def _tools(rng: random.Random, count: int, size: int) -> list[dict[str, Any]]:
    return [
        {
            "name": f"tool_{index}",
            "description": _prose(rng, size),
            "input_schema": {"type": "object", "properties": {}},
        }
        for index in range(count)
    ]


@dataclass
class Call:
    """One recorded call: what the client sent and the provider returned."""

    endpoint: str
    kind: str
    request: dict[str, Any]
    response: dict[str, Any]


def codex_session(calls: int) -> Iterator[Call]:
    """Yield Responses API calls with attribution and encrypted reasoning."""
    rng = random.Random(1)
    tools = _tools(rng, 10, 700)
    history: list[dict[str, Any]] = [
        {"type": "message", "role": "user", "content": "promptmark0 fix the build"}
    ]
    for index in range(calls):
        reasoning = {
            "type": "reasoning",
            "id": f"rs_{index}",
            "summary": [],
            "encrypted_content": "gAAAA" + rng.randbytes(1700).hex(),
        }
        output = [
            reasoning,
            {
                "type": "message",
                "role": "assistant",
                "content": [
                    {
                        "type": "output_text",
                        "text": f"replymark{index} " + _prose(rng, 1000),
                    }
                ],
            },
            {
                "type": "function_call",
                "call_id": f"call_{index}",
                "name": "shell",
                "arguments": f'{{"command": "run callmark{index}"}}',
            },
        ]
        yield Call(
            "/openai/v1/responses",
            "responses",
            {
                "model": "example-coder",
                "instructions": _prose(random.Random(2), 2000),
                "tools": tools,
                "input": list(history),
            },
            {
                "id": f"resp_{index}",
                "status": "completed",
                "output": output,
                "usage": {
                    "input_tokens": 1000 + index,
                    "output_tokens": 300,
                    "total_tokens": 1300 + index,
                    "attribution": {
                        "items": {
                            f"item_{uuid4().hex}": {"input_tokens": 7, "cached": True}
                            for _ in range(len(history) * 6)
                        }
                    },
                },
            },
        )
        history += output
        history.append(
            {
                "type": "function_call_output",
                "call_id": f"call_{index}",
                "output": f"resultmark{index} " + _prose(rng, 5000),
            }
        )


def anthropic_session(calls: int) -> Iterator[Call]:
    """Yield Messages API calls that resend 30 KB of tool definitions."""
    rng = random.Random(3)
    tools = _tools(rng, 20, 1430)
    history: list[dict[str, Any]] = [
        {"role": "user", "content": "promptmark0 fix the build"}
    ]
    for index in range(calls):
        content = [
            {"type": "text", "text": f"replymark{index} " + _prose(rng, 1000)},
            {
                "type": "tool_use",
                "id": f"toolu_{index}",
                "name": "shell",
                "input": {"command": f"run callmark{index}"},
            },
        ]
        yield Call(
            "/anthropic/v1/messages",
            "messages",
            {
                "model": "example-coder",
                "system": _prose(random.Random(4), 2000),
                "tools": tools,
                "messages": list(history),
            },
            {
                "id": f"msg_{index}",
                "role": "assistant",
                "content": content,
                "usage": {"input_tokens": 1000 + index, "output_tokens": 300},
            },
        )
        history.append({"role": "assistant", "content": content})
        history.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": f"toolu_{index}",
                        "content": f"resultmark{index} " + _prose(rng, 5000),
                    }
                ],
            }
        )


@dataclass
class Recorder:
    """Record calls like the gateway does and measure what each one wrote."""

    db: Session
    service: OpenAIGatewayService
    model: models.AIModel
    session_id: str
    written: set[str] = field(default_factory=set)
    statements: int = 0

    def record(self, call: Call) -> None:
        """Send one call through the recorder and drain the index queue."""
        self.service._begin_request_accounting()
        self.service._record_gateway_request(
            endpoint=call.endpoint,
            method="POST",
            status_code=200,
            duration=0.1,
            ai_model=self.model,
            requested_model="example-coder",
            request_payload=call.request,
            response_payload=call.response,
            upstream_response=call.response,
            endpoint_kind=call.kind,
        )
        get_gateway_usage_index_queue().drain()

    def table_bytes(self) -> Counter[str]:
        """Return the text and JSON bytes in every table a call wrote."""
        sizes: Counter[str] = Counter()
        self.db.expire_all()
        for name in sorted(self.written | CALL_TABLES):
            table = Base.metadata.tables[name]
            columns = " + ".join(
                f'coalesce(octet_length("{column.name}"::text), 0)'
                for column in table.columns
                if isinstance(column.type, (String, JSON, ARRAY))
            )
            sizes[name] = self.db.execute(
                text(f'SELECT coalesce(sum({columns}), 0) FROM "{name}"')
            ).scalar_one()
        return sizes

    @contextmanager
    def watching(self) -> Iterator[None]:
        """Note every table written while the context is open."""
        connection = self.db.connection()

        def note(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
            self.statements += 1
            if match := _WRITE.match(statement):
                self.written.add(match.group(1))

        event.listen(connection, "before_cursor_execute", note)
        try:
            yield
        finally:
            event.remove(connection, "before_cursor_execute", note)


@pytest.fixture
def recorder(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> Recorder:
    """Return a recorder bound to one agent session, with content capture on."""
    monkeypatch.setattr(settings, "model_gateway_auto_index_interactions", True)
    monkeypatch.setattr(settings, "model_gateway_capture_content", True)
    monkeypatch.setattr(settings, "session_search_index_enabled", True)
    bind = db_session.get_bind()

    def worker_session() -> Generator[Session, None, None]:
        yield Session(bind=bind, join_transaction_mode="create_savepoint")

    monkeypatch.setattr(
        "preloop.services.gateway_usage_index_queue.get_db_session", worker_session
    )
    # An optional extra model call, not part of storing this one.
    monkeypatch.setattr(
        OpenAIGatewayService,
        "_maybe_refresh_runtime_session_summary",
        lambda *_args, **_kwargs: None,
    )
    model = crud_ai_model.create_with_account(
        db_session,
        obj_in={
            "name": "Example model",
            "model_identifier": "example-coder",
            "provider_name": "openai",
            "api_key": "synthetic-test-key",
            "model_parameters": {},
            "meta_data": {
                "gateway": {"enabled": True, "model_alias": "example-coder"},
                "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            },
        },
        account_id=test_user.account_id,
    )
    session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="custom",
        session_source_id="size-budget",
        session_reference="size-budget",
        runtime_principal_type="custom",
        runtime_principal_id="size-budget",
        runtime_principal_name="Example Agent",
        started_at=datetime.now(UTC),
        last_activity_at=datetime.now(UTC),
    )
    key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Example key",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={
            "runtime_session_id": str(session.id),
            "runtime_principal": {
                "type": "custom",
                "id": "size-budget",
                "name": "Example Agent",
            },
        },
    )
    db_session.flush()
    return Recorder(
        db=db_session,
        service=OpenAIGatewayService(
            db_session,
            ModelGatewayAuthContext(token="test", user=test_user, api_key=key),
        ),
        model=model,
        session_id=str(session.id),
    )


#: Ceilings per session shape, close to today's cost, so that one shape cannot
#: grow inside the slack of the other.
SHAPES = ((codex_session, 38_000), (anthropic_session, 65_000))


def test_a_call_stays_inside_the_size_budget(recorder: Recorder) -> None:
    """The mean call fits the budget and call 40 costs about what call 5 did."""
    means: dict[str, float] = {}
    report: list[str] = []
    failures: list[str] = []
    for shape, ceiling in SHAPES:
        start = recorder.table_bytes()
        single: dict[int, Counter[str]] = {}
        for number, call in enumerate(shape(CALLS), start=1):
            measured = number in (5, CALLS)
            before = recorder.table_bytes() if measured else None
            with recorder.watching():
                recorder.record(call)
            if before is not None:
                single[number] = recorder.table_bytes()
                single[number].subtract(before)
        added = recorder.table_bytes()
        added.subtract(start)

        name = shape.__name__
        means[name] = added.total() / CALLS
        report.append(f"{name}: {means[name]:,.0f} bytes per call")
        report += [
            f"  {table:32} mean {added[table] / CALLS:>9,.0f}"
            f"  call 5 {single[5][table]:>9,}"
            f"  call {CALLS} {single[CALLS][table]:>9,}"
            for table in sorted(added)
        ]
        if means[name] > ceiling:
            failures.append(f"{name} is over its ceiling of {ceiling:,}")
        if single[CALLS].total() > MAX_SESSION_GROWTH * single[5].total():
            failures.append(f"{name} costs more per call as the session grows")
        failures += [
            f"{name} wrote nothing to {table}, so nothing was measured"
            for table in (
                "api_usage",
                "gateway_call_body",
                "gateway_usage_search_document",
                "runtime_session_activity",
                "session_search_document",
            )
            if single[CALLS][table] <= 0
        ]
    if unknown := recorder.written - CALL_TABLES:
        failures.append(f"a call writes tables not listed here: {sorted(unknown)}")
    mean = sum(means.values()) / len(means)
    report.append(f"mean {mean:,.0f} of {BUDGET_BYTES_PER_CALL:,} bytes per call")
    if mean > BUDGET_BYTES_PER_CALL:
        failures.append("the mean call is over the budget")
    print("\n" + "\n".join(report))
    assert not failures, "\n".join([*failures, *report])


def test_no_unlisted_table_is_keyed_by_gateway_call() -> None:
    """A new per-call table has to be added to the budget on purpose."""
    keyed = {
        name
        for name, table in Base.metadata.tables.items()
        if "api_usage_id" in table.columns
    }
    assert keyed <= KEYED_BY_CALL


@pytest.mark.parametrize("shape", [codex_session, anthropic_session])
def test_search_finds_text_at_the_call_that_introduced_it(
    recorder: Recorder, shape: Any
) -> None:
    """Each marker is stored once, on the call that added it."""
    for call in shape(4):
        recorder.record(call)
    usage_ids = [
        str(row.id)
        for row in recorder.db.query(models.ApiUsage)
        .filter(models.ApiUsage.runtime_session_id == recorder.session_id)
        .order_by(models.ApiUsage.timestamp, models.ApiUsage.total_tokens)
    ]
    assert len(usage_ids) == 4

    def sources(query: str) -> set[str]:
        rows = crud_session_search_document.search_account_chunks(
            recorder.db, account_id=recorder.model.account_id, query=query
        )
        return {row.source_id for row in rows}

    assert sources("promptmark0") == {usage_ids[0]}
    for index in range(4):
        assert sources(f"replymark{index}") == {usage_ids[index]}
        assert sources(f"callmark{index}") == {usage_ids[index]}
    # A tool result belongs to the call that sent it to the model.
    for index in range(3):
        assert sources(f"resultmark{index}") == {usage_ids[index + 1]}
    assert not sources("attribution")

    # The usage search finds a prompt word too: the CLI looks up a validation
    # token this way.
    now = datetime.now(UTC)
    found = crud_gateway_usage_search_document.search_account_documents(
        recorder.db,
        account_id=str(recorder.model.account_id),
        start_date=now - timedelta(days=1),
        end_date=now + timedelta(days=1),
        query="promptmark0",
    )
    assert [item["api_usage_id"] for item in found["items"]] == usage_ids[:1]


def test_unread_provider_fields_are_not_stored(recorder: Recorder) -> None:
    """No copy keeps attribution or ciphertext; the reply and tokens survive."""
    *_, call = codex_session(3)
    ciphertext = call.response["output"][0]["encrypted_content"]
    recorder.record(call)

    usage = recorder.db.query(models.ApiUsage).one()
    activity = recorder.db.query(models.RuntimeSessionActivity).one()
    assert usage.meta_data["usage_details"] == {
        "input_tokens": 1002,
        "output_tokens": 300,
        "total_tokens": 1302,
    }
    (stored_body,) = recorder.db.query(models.GatewayCallBody)
    call_read = crud_gateway_call_body.load_gateway_call(
        recorder.db, usage.id, account_id=usage.account_id
    )
    response = call_read["response"]
    assert response["usage"] == usage.meta_data["usage_details"]
    reasoning, message, tool_call = response["output"]
    assert reasoning["encrypted_content_length"] == len(ciphertext)
    assert "encrypted_content" not in reasoning
    assert message["content"][0]["text"].startswith("replymark2 ")
    assert tool_call["name"] == "shell"
    # Not in the reasoning items the client sent back either.
    stored = json.dumps(
        [activity.metadata_, stored_body.body, stored_body.preview, usage.meta_data]
    )
    assert "gAAAA" not in stored
    assert "attribution" not in stored
    # The payload that may still be streaming to the client is untouched.
    assert call.response["usage"]["attribution"]["items"]
    assert call.response["output"][0]["encrypted_content"] == ciphertext
