"""A tool of somebody else that is named ``ask_user`` is a call, not a question.

Some coding agents ship a native ``ask_user`` and any MCP server can publish
one. The stored name is then exactly ``ask_user``, and an answer to it would
approve the call.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.api.endpoints.public_approval import _to_public_request
from preloop.models import models
from preloop.models.crud import crud_approval_request
from preloop.models.schemas.approval_request import (
    ApprovalRequestResponse,
    approval_question_context,
)
from preloop.services.approval_park import answer_from_request, answers_prompt_block
from preloop.services.approval_rule_context import keeps_original_call
from preloop.services.approval_service import ApprovalService
from preloop.services.approval_summary import fallback_approval_summary
from preloop.services.event_webhooks.emitters import approval_created_data
from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)
from preloop.utils.approval_origin import (
    EXTERNAL_GRANT_MARKER,
    TOOL_ORIGIN_MARKER,
    is_own_tool,
    shown_tool_name,
)

ASKED = {"question": "Delete the staging bucket?", "options": ["Yes", "No"]}

#: What each route hands to the store for a tool that is named ``ask_user``:
#: rule context, server stamps, and the name clients get.
FOREIGN: dict[str, tuple[Optional[dict[str, Any]], dict[str, Any], str]] = {
    "mcp_gateway": ({"tool_source": "mcp"}, {}, "mcp/ask_user"),
    "permission_hook": (
        {"source": "agent_permission_hook"},
        {TOOL_ORIGIN_MARKER: "native", "_preloop_source": "example_cli"},
        "agent/ask_user",
    ),
    "external_runtime": (
        None,
        {
            TOOL_ORIGIN_MARKER: "native",
            EXTERNAL_GRANT_MARKER: {"fingerprint": "f", "source": "example"},
        },
        "agent/ask_user",
    ),
    "tool_registry": ({"source": "registry"}, {}, "mcp/ask_user"),
}
OWN: dict[str, tuple[Optional[dict[str, Any]], dict[str, Any]]] = {
    "gateway": ({"tool_source": "builtin"}, {}),
    "old_row": (None, {}),
    "old_row_with_a_rule": ({"source": "tool_access_rule"}, {}),
}


async def _store(
    rule_context: Optional[dict[str, Any]], stamps: dict[str, Any]
) -> models.ApprovalRequest:
    """Store one ``ask_user`` request and return the row given to the database."""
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
    ):
        await service.create_approval_request(
            account_id=str(uuid.uuid4()),
            tool_configuration_id=uuid.uuid4(),
            approval_workflow_id=uuid.uuid4(),
            tool_name="ask_user",
            tool_args=dict(ASKED),
            server_args=stamps,
            rule_context=rule_context,
        )
    row = next(
        call.args[0]
        for call in db.add.call_args_list
        if isinstance(call.args[0], models.ApprovalRequest)
    )
    return row


def _response(row: models.ApprovalRequest) -> dict[str, Any]:
    row.responses = []
    row.decided_by_ai = False
    row.timeout_decision = row.timeout_decision or "decline"
    return ApprovalRequestResponse.model_validate(row).model_dump(mode="json")


@pytest.mark.asyncio
@pytest.mark.parametrize("route", FOREIGN)
async def test_no_route_stores_a_foreign_tool_as_a_question(route: str) -> None:
    """The response, its name and the timeout treat it as a call."""
    context, stamps, shown = FOREIGN[route]
    row = await _store(context, stamps)
    assert row.tool_name == "ask_user"  # Replays and grants need the real name.
    assert row.rule_context and row.rule_context["tool_source"] != "builtin"
    assert row.asks_question is False

    body = _response(row)
    assert body["is_question"] is False
    # The apps draw a question for this name whatever ``is_question`` says.
    assert body["tool_name"] == shown
    assert body["called_name"] == "ask_user"


@pytest.mark.asyncio
async def test_preloops_own_question_stays_one() -> None:
    row = await _store({"tool_source": "builtin"}, {})
    body = _response(row)
    assert body["is_question"] is True
    assert (body["tool_name"], body["called_name"]) == ("ask_user", None)
    assert body["question_options"] == ["Yes", "No"]


@pytest.mark.parametrize("route", FOREIGN)
def test_a_row_stored_before_the_stamp(route: str) -> None:
    context, stamps, shown = FOREIGN[route]
    args = {**ASKED, **stamps}
    assert approval_question_context("ask_user", args, context)["is_question"] is False
    assert shown_tool_name("ask_user", args, context) == shown


@pytest.mark.parametrize("route", OWN)
def test_an_older_question_stays_one(route: str) -> None:
    context, stamps = OWN[route]
    args = {**ASKED, **stamps}
    assert approval_question_context("ask_user", args, context)["is_question"] is True
    assert shown_tool_name("ask_user", args, context) == "ask_user"


def test_a_name_that_differs_in_case_only() -> None:
    """Android compares the name of a push without case."""
    assert shown_tool_name("Ask_User", ASKED, None) == "agent/Ask_User"
    assert shown_tool_name("Bash", {}, None) == "Bash"


@pytest.mark.parametrize("route", FOREIGN)
def test_the_push_asks_for_approval(route: str) -> None:
    context, stamps, shown = FOREIGN[route]
    payload = NotificationPayloadBuilder.new_approval_request(
        request_id=str(uuid.uuid4()),
        tool_name="ask_user",
        tool_args={**ASKED, **stamps},
        rule_context=context,
    )
    data = payload["data"]
    assert data["request_kind"] == "approval"
    assert data["type"] == "new_approval_request"
    assert data["tool_name"] == shown
    assert "is_question" not in data and "question_options" not in data
    assert not payload["aps"]["category"].startswith("QUESTION")
    assert "question" not in payload["aps"]["alert"]["title"].lower()


def test_the_public_page_asks_for_approval() -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tool_name="ask_user",
        tool_args=dict(ASKED),
        rule_context={"tool_source": "mcp"},
        agent_reasoning=None,
        status="pending",
        requested_at=datetime.utcnow(),
        expires_at=None,
        resolved_at=None,
    )
    public = _to_public_request(row, [])  # type: ignore[arg-type]
    assert public.is_question is False
    assert public.tool_name == "mcp/ask_user"
    assert public.question is None and public.question_options == []


def test_the_summary_says_it_is_a_call() -> None:
    summary = fallback_approval_summary("ask_user", ASKED, {"tool_source": "mcp"})
    assert summary.startswith("Allow ask_user with ")
    assert fallback_approval_summary("ask_user", ASKED) == ASKED["question"]


def test_a_policy_hold_keeps_the_call_with_its_caller() -> None:
    hold = {"source": "sensitive_data_rule", "target": "tool.args"}
    assert keeps_original_call("ask_user", {**hold, "tool_source": "mcp"})
    assert not keeps_original_call("ask_user", {**hold, "tool_source": "builtin"})


def test_a_resumed_run_is_told_to_make_the_call() -> None:
    """An approval is not an answer: the call has not run yet."""
    row = SimpleNamespace(
        id=uuid.uuid4(),
        status="approved",
        tool_name="ask_user",
        tool_args=dict(ASKED),
        rule_context={"tool_source": "mcp"},
        resolved_at=None,
        approver_comment=None,
    )
    prompt = answers_prompt_block(answer_from_request(row))
    assert "has NOT run yet" in prompt


@pytest.mark.parametrize(
    ("route", "asks"),
    [(name, False) for name in FOREIGN] + [(name, True) for name in OWN],
)
def test_the_database_agrees(db_session: Session, route: str, asks: bool) -> None:
    """The lists and counts use SQL, the pages use Python."""
    context, stamps = (FOREIGN[route][:2]) if route in FOREIGN else OWN[route]
    account = models.Account(organization_name=f"Example {uuid.uuid4().hex[:8]}")
    db_session.add(account)
    db_session.flush()
    workflow = models.ApprovalWorkflow(
        account_id=account.id, name="Example", approval_type="standard"
    )
    db_session.add(workflow)
    db_session.flush()
    row = models.ApprovalRequest(
        account_id=account.id,
        approval_workflow_id=workflow.id,
        tool_name="ask_user",
        tool_args={**ASKED, **stamps},
        rule_context=context,
        status="pending",
        requested_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    db_session.add(row)
    db_session.flush()
    stored = (
        db_session.query(crud_approval_request.asks_question())
        .filter(models.ApprovalRequest.id == row.id)
        .scalar()
    )
    assert stored is asks
    assert row.asks_question is asks
    assert is_own_tool(row.tool_args, row.rule_context) is asks


@pytest.mark.asyncio
@pytest.mark.parametrize("route", FOREIGN)
async def test_live_updates_and_webhooks_say_the_real_name(route: str) -> None:
    """Both carry ``called_name`` as the API does."""
    context, stamps, shown = FOREIGN[route]
    row = await _store(context, stamps)
    row.id = uuid.uuid4()
    row.requested_at = datetime(2026, 12, 1, 10, 0, 0)
    service = ApprovalService(AsyncMock(), "https://preloop.example.com")
    publisher = MagicMock()
    publisher.nc.publish = AsyncMock()
    enqueue = AsyncMock(return_value=SimpleNamespace(skipped_queue_full=False))
    module = "preloop.services.approval_service"
    with (
        patch(f"{module}.get_task_publisher", AsyncMock(return_value=publisher)),
        patch.object(service, "_end_read_transaction", new=AsyncMock()),
        patch(
            "preloop.models.crud.owner_consent.get_by_approval_async",
            AsyncMock(return_value=None),
        ),
        patch(
            "preloop.services.realtime_visibility.event_visible",
            AsyncMock(return_value=True),
        ),
        patch(
            "preloop.services.event_webhooks.approval_shim.sync_shim_endpoint_async",
            AsyncMock(return_value=MagicMock()),
        ),
        patch(
            "preloop.services.event_webhooks.outbox.enqueue_raw_delivery_async",
            enqueue,
        ),
    ):
        await service._broadcast_approval_update(row, "requested", webhook=False)
        await service.post_webhook_notification(
            row,
            SimpleNamespace(
                approval_type="standard",
                approval_config=None,
                channel_configs={"webhook": {"url": "https://receiver.example.com"}},
            ),
        )
    live = json.loads(publisher.nc.publish.await_args.args[1])
    assert live["called_name"] == "ask_user"
    assert live["tool_name"] == shown
    sent = enqueue.await_args.kwargs["payload"]
    assert (sent["tool_name"], sent["called_name"]) == ("ask_user", "ask_user")
    event = approval_created_data(row)
    assert (event["tool_name"], event["called_name"]) == ("ask_user", "ask_user")
