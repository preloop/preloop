"""``input_schema`` is a form only when Preloop's own asking tools send it.

On any other call it is an argument like the others. Taken for a form, it kept
the approver from approving in a row or from an alert, asked for an answer that
nobody reads, and took away a timeout decision the workflow had chosen.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.api.endpoints.approval_requests import _resolve_form_answer
from preloop.models import models
from preloop.models.schemas.approval_request import (
    ApprovalDecision,
    ApprovalRequestResponse,
)
from preloop.services.approval_service import ApprovalService
from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)
from preloop.services.question_schema import prepare_answer, question_form

SCHEMA = {
    "type": "object",
    "properties": {"note": {"type": "string"}},
    "required": ["note"],
}
ARGS: dict[str, Any] = {
    "name": "create_ticket",
    "input_schema": SCHEMA,
    "items": [{"id": "1", "title": "One"}],
    "question": "All good?",
    "options": ["Yes", "No"],
}
BUILTIN = {"tool_source": "builtin"}

#: tool, rule context, whether ``input_schema`` is the form of the decision
CASES = [
    pytest.param("register_tool", None, False, id="native_tool"),
    pytest.param("register_tool", {"tool_source": "mcp"}, False, id="mcp_tool"),
    pytest.param("ask_user", {"tool_source": "mcp"}, False, id="mcp_ask_user"),
    pytest.param(
        "request_approval", {"tool_source": "mcp"}, False, id="mcp_request_approval"
    ),
    pytest.param("ask_user", BUILTIN, True, id="own_question"),
    pytest.param("request_approval", BUILTIN, True, id="own_request_approval"),
    pytest.param("request_approval", None, True, id="older_request_approval"),
]


def _row(tool: str, context: Optional[dict[str, Any]]) -> models.ApprovalRequest:
    return models.ApprovalRequest(
        id=uuid.uuid4(),
        account_id=uuid.uuid4(),
        approval_workflow_id=uuid.uuid4(),
        tool_name=tool,
        tool_args=dict(ARGS),
        rule_context=context,
        status="pending",
        requested_at=datetime.utcnow(),
        responses=[],
        decided_by_ai=False,
        timeout_decision="decline",
    )


@pytest.mark.parametrize(("tool", "context", "form"), CASES)
def test_the_response(tool: str, context: Any, form: bool) -> None:
    body = ApprovalRequestResponse.model_validate(_row(tool, context)).model_dump(
        mode="json"
    )
    assert body["has_answer_form"] is form
    assert body["question_schema"] == (SCHEMA if form else None)
    assert bool(body["question_items"]) is form
    assert bool(body["question_options"]) is form
    # It is never lost: a client shows it with the other arguments.
    assert body["tool_args"]["input_schema"] == SCHEMA


@pytest.mark.parametrize(("tool", "context", "form"), CASES)
def test_the_push(tool: str, context: Any, form: bool) -> None:
    payload = NotificationPayloadBuilder.new_approval_request(
        request_id=str(uuid.uuid4()),
        tool_name=tool,
        tool_args=dict(ARGS),
        rule_context=context,
        summary="Allow it?",
    )
    assert payload["data"]["has_answer_form"] is form
    assert payload["data"]["requires_open"] is form
    if not form:
        assert payload["aps"]["category"] == "APPROVAL_REQUEST"


@pytest.mark.parametrize(("tool", "context", "form"), CASES)
def test_the_decision(tool: str, context: Any, form: bool) -> None:
    """A plain approval of an ordinary call is accepted, a form needs its answer."""
    row = _row(tool, context)
    assert (question_form(row)[0] is not None) is form
    if form:
        answer, _ = prepare_answer(row, {"note": "fine"})
        assert answer == {"note": "fine"}
    else:
        decision = ApprovalDecision(approved=True, comment="ok")
        assert _resolve_form_answer(row, decision, author=None, approving=True) == (
            None,
            "ok",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "context", "form"), CASES)
async def test_the_timeout(tool: str, context: Any, form: bool) -> None:
    """The workflow's choice to approve at timeout holds for an ordinary call."""
    db = AsyncMock(run_sync=AsyncMock(return_value=None))
    db.add = MagicMock()
    service = ApprovalService(db, "https://preloop.example.com")
    with (
        patch.object(service, "_broadcast_approval_update", new=AsyncMock()),
        patch.object(service, "_enqueue_lifecycle", new=AsyncMock()),
        patch.object(service, "_record_event", new=AsyncMock()),
        patch.object(
            service,
            "_storage_redacted_tool_args",
            new=AsyncMock(side_effect=lambda _a, **kw: dict(kw["tool_args"])),
        ),
        patch(
            "preloop.services.approval_window.can_approve_on_timeout",
            return_value=True,
        ),
    ):
        await service.create_approval_request(
            account_id=str(uuid.uuid4()),
            tool_configuration_id=uuid.uuid4(),
            approval_workflow_id=uuid.uuid4(),
            tool_name=tool,
            tool_args=dict(ARGS),
            # A new row of these names without a source is somebody else's.
            rule_context=context or (BUILTIN if form else None),
            timeout_workflow=SimpleNamespace(),  # type: ignore[arg-type]
        )
    row = next(
        call.args[0]
        for call in db.add.call_args_list
        if isinstance(call.args[0], models.ApprovalRequest)
    )
    assert row.timeout_decision == ("decline" if form else "approve")
