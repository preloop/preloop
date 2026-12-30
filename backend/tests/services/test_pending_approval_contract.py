"""What a program reads while its call waits, and who may read the request."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import jsonschema
import pytest
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from preloop.services.approval_outcome import ApprovalOutcome, PendingApproval
from preloop.services.dynamic_fastmcp import (
    _segment_redacted_result,
    _with_approval_outcomes,
)
from preloop.services.initialize_mcp import _can_poll_approval

STRING_SCHEMA = {
    "type": "object",
    "properties": {"result": {"type": "string"}},
    "required": ["result"],
    "x-fastmcp-wrap-result": True,
}

PENDING = PendingApproval(
    request_id="8f14e45f-0000-4000-8000-000000000000",
    poll_interval_seconds=15,
    timeout_seconds=300,
)


def _result(structured: dict[str, Any] | None) -> ToolResult:
    text = json.dumps({"status": "pending_approval", "request_id": PENDING.request_id})
    return ToolResult(
        content=[TextContent(type="text", text=text)], structured_content=structured
    )


def test_a_pending_call_says_so_where_decisions_are_put() -> None:
    """The text stays one JSON object and the result stays no error."""
    before = _result(None)
    after = _with_approval_outcomes(before, [PENDING])
    assert after.content == before.content
    assert after.is_error is False
    assert after.structured_content is None
    [state] = after.meta["preloop.dev/approval-outcomes"]
    assert state == {
        "required": True,
        "request_id": PENDING.request_id,
        "status": "pending",
        "poll_tool": "get_approval_status",
        "poll_interval_seconds": 15,
        "timeout_seconds": 300,
    }


def test_a_pending_builtin_keeps_its_declared_result() -> None:
    """Clients check a built-in result against its schema: ``result`` stays."""
    after = _with_approval_outcomes(
        _result({"result": "{}"}), [PENDING], output_schema=STRING_SCHEMA
    )
    assert after.structured_content["result"] == "{}"
    assert after.structured_content["approval_outcomes"][0]["status"] == "pending"


def test_closed_output_keeps_operation_fields_and_metadata() -> None:
    """A tool may own approval_outcomes and forbid all additional properties."""
    schema = {
        "type": "object",
        "properties": {"approval_outcomes": {"type": "string"}},
        "required": ["approval_outcomes"],
        "additionalProperties": False,
    }
    original = {"approval_outcomes": "operation value"}
    result = ToolResult(
        content="Example", structured_content=original, meta={"operation": "lookup"}
    )
    decision = ApprovalOutcome(request_id=PENDING.request_id, status="approved")
    wire = _with_approval_outcomes(
        result, [decision], output_schema=schema
    ).to_mcp_result()
    jsonschema.validate(wire.structured_content, schema)
    assert wire.structured_content == original
    assert wire.meta["operation"] == "lookup"
    assert wire.meta["preloop.dev/approval-outcomes"] == [decision.model_dump()]
    assert decision.request_id in wire.content[-1].text


def test_wrapped_result_uses_only_released_text_after_redaction() -> None:
    """A segment replacement must survive validation without leaking the original."""
    before = ToolResult(content="private", structured_content={"result": "private"})
    released = _segment_redacted_result(before, "example")
    decision = ApprovalOutcome(request_id=PENDING.request_id, status="approved")
    wire = _with_approval_outcomes(
        released, [decision], output_schema=STRING_SCHEMA
    ).to_mcp_result()
    jsonschema.validate(wire.structured_content, STRING_SCHEMA)
    assert wire.structured_content["result"] == "[REDACTED:example]"
    assert "private" not in wire.model_dump_json()


def _caller(**values: Any) -> Any:
    fields = {
        "account_id": "a",
        "api_key_id": str(uuid4()),
        "managed_agent_id": None,
        "runtime_session_id": None,
        "flow_execution_id": None,
        "allowed_flow_tools": None,
        "tool_surface": None,
        "credential_type": "legacy",
    }
    return SimpleNamespace(**{**fields, **values})


def _request(caller: Any, **values: Any) -> Any:
    fields = {
        "account_id": caller.account_id,
        "api_key_id": caller.api_key_id,
        "managed_agent_id": caller.managed_agent_id,
        "runtime_session_id": caller.runtime_session_id,
        "execution_id": None,
        "rule_context": {},
        "tool_name": "create_refund",
    }
    return SimpleNamespace(**{**fields, **values})


@pytest.mark.asyncio
@pytest.mark.parametrize("old_key", [uuid4(), None])
async def test_a_new_key_of_the_agent_reads_its_request(old_key: Any) -> None:
    """Replacing or deleting the first key does not strand the call."""
    caller = _caller(managed_agent_id=str(uuid4()))
    assert await _can_poll_approval(None, caller, _request(caller, api_key_id=old_key))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller_values", "request_values"),
    [
        # Another agent of the same account.
        ({"managed_agent_id": str(uuid4())}, {"managed_agent_id": uuid4()}),
        # A key that names no agent has only itself to go by.
        ({"runtime_session_id": "s"}, {"api_key_id": uuid4()}),
        ({"managed_agent_id": str(uuid4())}, {"managed_agent_id": None}),
        # Another session of the agent.
        (
            {"managed_agent_id": str(uuid4()), "runtime_session_id": str(uuid4())},
            {"api_key_id": uuid4(), "runtime_session_id": uuid4()},
        ),
        # A caller without a key, such as another kind of sign-in.
        (
            {"managed_agent_id": str(uuid4()), "api_key_id": None},
            {"api_key_id": uuid4()},
        ),
        # Another account.
        ({"managed_agent_id": str(uuid4())}, {"account_id": "b"}),
        # A restricted runtime stays bound to its own key.
        (
            {"managed_agent_id": str(uuid4()), "credential_type": "restricted_runtime"},
            {"api_key_id": uuid4()},
        ),
    ],
)
async def test_nobody_else_reads_it(
    caller_values: dict[str, Any], request_values: dict[str, Any]
) -> None:
    """Only the key may differ, and only for the same agent."""
    caller = _caller(**caller_values)
    request = _request(caller, **request_values)
    assert not await _can_poll_approval(None, caller, request)


@pytest.mark.parametrize(
    ("age", "remaining", "interval"),
    [(10, 86400, 15), (301, 86099, 60), (3601, 604800, 300), (7210, 8, 8)],
)
def test_status_interval_follows_request_age_and_deadline(
    age: int, remaining: int, interval: int
) -> None:
    """The schedule survives a repeat and includes the end of the window."""
    from datetime import UTC, datetime, timedelta

    from preloop.services.approval_polling import polling_fields

    now = datetime.now(UTC)
    result = polling_fields(
        uuid4(),
        requested_at=now - timedelta(seconds=age),
        expires_at=now + timedelta(seconds=remaining),
    )
    assert result["timeout_seconds"] == remaining
    assert result["poll_interval_seconds"] == interval
    assert "every 5 minutes" in result["message"]
