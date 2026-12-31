"""A person corrects a held call, and only the corrected call runs.

The real MCP server, rules, approval service and database, with committed rows
as a server has them. The upstream server is a recorder in memory.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.types import ImageContent
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services import approval_edit
from preloop.services.approval_edit import EditRefusedError
from preloop.services.mcp_code_catalog import CodeEntry
from preloop.services.mcp_client_pool import UpstreamToolContent
from tests.corrected_calls import CALL, Shop, shop_fixture  # noqa: F401

pytestmark = pytest.mark.asyncio


def said(result: Any) -> str:
    """The text an agent reads."""
    return "\n".join(block.text for block in result.content)


async def test_only_the_corrected_call_runs(shop: Shop) -> None:
    """The agent gets the corrected result and reads what a person changed."""
    waiting, request_id = await shop.held()
    assert shop.row(request_id).can_edit_arguments is True
    decided = await shop.correct(request_id, amount=80)
    assert decided is not None and decided.status == "approved"

    result = await asyncio.wait_for(waiting, 15)

    assert shop.sent == [("create_refund", {**CALL, "amount": 80})]
    assert result.is_error is False
    # The tool's own blocks, as after an ordinary approval, not JSON of them.
    assert result.content[1].text == "refunded 80"
    assert "amount is now 80" in said(result)
    assert "did not run" in said(result)
    [outcome] = result.meta["preloop.dev/approval-outcomes"]
    assert outcome["changed_arguments"] == [
        {"name": "amount", "value": 80, "removed": False}
    ]
    assert outcome["arguments_changed_by"] == "Jane Doe"

    row = shop.row(request_id)
    assert row.tool_args["amount"] == 80
    [edit] = row.argument_history
    assert edit["by_name"] == "Jane Doe" and edit["channel"] == "console"
    assert edit["changes"][0]["before"] == 120 and edit["changes"][0]["after"] == 80


async def test_other_content_of_the_result_stays_as_it_was(shop: Shop) -> None:
    """An image of a corrected call is still an image."""
    image = ImageContent(type="image", data="aGk=", mimeType="image/png")

    async def picture(*_: Any) -> Any:
        return UpstreamToolContent([image], is_error=False)

    shop.answer = picture
    waiting, request_id = await shop.held()
    await shop.correct(request_id, amount=80)
    result = await asyncio.wait_for(waiting, 15)
    assert result.content[1].model_dump() == image.model_dump()


async def test_the_original_can_never_run_afterwards(shop: Shop) -> None:
    """Polling and asking again return the one result."""
    waiting, request_id = await shop.held()
    await shop.correct(request_id, amount=80)
    await asyncio.wait_for(waiting, 15)
    for _ in range(2):
        answer = await shop.status(request_id)
        assert "refunded 80" in json.dumps(answer["tool_result"])
        assert "amount is now 80" in answer["argument_changes_note"]
    assert len(shop.sent) == 1
    # A new call with the original arguments is a new question.
    again, second = await shop.held()
    assert second != request_id and len(shop.sent) == 1
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)


async def test_a_retry_after_a_disconnect_gets_the_corrected_result(
    shop: Shop,
) -> None:
    """The original arguments join the request, and the correction runs once."""
    waiting, request_id = await shop.held()
    await asyncio.sleep(0.2)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await shop.correct(request_id, amount=80)
    assert shop.sent == []

    result = await asyncio.wait_for(shop.call(), 20)

    assert shop.sent == [("create_refund", {**CALL, "amount": 80})]
    assert "amount is now 80" in said(result)
    assert "tool_result" in await shop.status(request_id)
    assert len(shop.sent) == 1
    assert len(shop.rows()) == 1


async def test_a_poll_runs_the_corrected_call_once(shop: Shop) -> None:
    """A call that was told to poll is corrected the same way."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, request_id = await shop.held()
    pending = await asyncio.wait_for(waiting, 15)
    assert "pending_approval" in said(pending)
    await shop.correct(request_id, amount=80)
    answers = await asyncio.gather(*(shop.status(request_id) for _ in range(4)))
    assert shop.sent == [("create_refund", {**CALL, "amount": 80})]
    assert any("tool_result" in answer for answer in answers)
    final = await shop.status(request_id)
    assert final["approval_outcome"]["changed_arguments"][0]["value"] == 80


async def test_a_denied_correction_does_not_run(shop: Shop) -> None:
    """The person reads the rule, and can change the call again."""
    shop.rule("deny", "args.amount > 1000", priority=1, description="No big refunds")
    waiting, request_id = await shop.held()
    with pytest.raises(EditRefusedError, match="No big refunds") as refused:
        await shop.correct(request_id, amount=5000)
    assert refused.value.code == "denied_by_rule"
    row = shop.row(request_id)
    assert row.status == "pending" and row.tool_args["amount"] == 120
    assert not row.responses and not row.argument_edits
    await shop.correct(request_id, amount=70)
    await asyncio.wait_for(waiting, 15)
    assert shop.sent == [("create_refund", {**CALL, "amount": 70})]


async def test_a_changed_target_is_judged_too(shop: Shop) -> None:
    """Another account in the arguments meets the rules for that account."""
    shop.rule("deny", "args.account == 'other'", priority=1, description="Own account")
    waiting, request_id = await shop.held()
    with pytest.raises(EditRefusedError, match="Own account"):
        await shop.correct(request_id, account="other")
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    assert shop.sent == []


async def test_a_stricter_route_decides_the_correction(shop: Shop) -> None:
    """An edit cannot skip an approver: the call moves and waits there."""
    shop.rule(
        "require_approval",
        "args.amount > 500",
        priority=1,
        approval_workflow_id=shop.strict_id,
    )
    waiting, request_id = await shop.held()
    await shop.correct(request_id, amount=900)
    row = shop.row(request_id)
    assert row.status == "pending"
    assert row.approval_workflow_id == shop.strict_id
    assert not row.responses and row.timeout_decision == "decline"
    assert row.argument_history[0]["sent_to_other_approvers"] is True
    await asyncio.sleep(2.5)
    assert not waiting.done() and shop.sent == []

    await shop.decide(request_id, person=1, arguments_version=1)
    result = await asyncio.wait_for(waiting, 15)
    assert shop.sent == [("create_refund", {**CALL, "amount": 900})], said(result)


async def test_a_quorum_starts_again(shop: Shop) -> None:
    """A vote for the first arguments is not a vote for the second."""
    shop.workflow(approvals_required=2)
    waiting, request_id = await shop.held()
    await shop.decide(request_id, person=1, arguments_version=0)
    await shop.correct(request_id, amount=80)
    row = shop.row(request_id)
    assert row.status == "pending"
    assert [vote["user_id"] for vote in row.responses] == [str(shop.people[0])]
    superseded = [v for v in row.decision_evidence["votes"] if v.get("superseded")]
    assert len(superseded) == 1

    with pytest.raises(EditRefusedError, match="Jane Doe changed") as stale:
        await shop.decide(request_id, person=1, arguments_version=0)
    assert stale.value.code == "arguments_changed"
    await shop.decide(request_id, person=1, arguments_version=1)
    assert shop.row(request_id).status == "approved"
    await asyncio.wait_for(waiting, 15)
    assert shop.sent == [("create_refund", {**CALL, "amount": 80})]


async def test_an_old_client_is_shown_the_change_once(shop: Shop) -> None:
    """A client that sends no version cannot approve what it never showed."""
    shop.workflow(approvals_required=2)
    waiting, request_id = await shop.held()
    await shop.correct(request_id, amount=80)
    with pytest.raises(EditRefusedError, match="amount"):
        await shop.decide(request_id, person=1)
    await shop.decide(request_id, person=1)
    await asyncio.wait_for(waiting, 15)
    assert shop.sent == [("create_refund", {**CALL, "amount": 80})]


async def test_one_of_two_editors_wins(shop: Shop) -> None:
    """Two corrections of the same version: one runs, the other is refused."""
    waiting, request_id = await shop.held()
    results = await asyncio.gather(
        shop.correct(request_id, amount=80),
        shop.correct(request_id, person=1, amount=90),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, EditRefusedError)]
    assert len(refused) == 1, results
    await asyncio.wait_for(waiting, 15)
    assert len(shop.sent) == 1
    assert shop.sent[0][1]["amount"] == shop.row(request_id).tool_args["amount"]


async def test_approve_and_edit_at_the_same_time(shop: Shop) -> None:
    """Whoever is first decides what runs, and it runs once."""
    waiting, request_id = await shop.held()
    await asyncio.gather(
        shop.decide(request_id, person=1, arguments_version=0),
        shop.correct(request_id, amount=80),
        return_exceptions=True,
    )
    await asyncio.wait_for(waiting, 15)
    row = shop.row(request_id)
    assert len(shop.sent) == 1
    assert shop.sent[0][1]["amount"] == row.tool_args["amount"]
    assert (row.tool_args["amount"] == 80) is bool(row.argument_edits)


async def test_an_edit_of_a_decided_request_is_refused(shop: Shop) -> None:
    """A correction that comes too late changes nothing."""
    waiting, request_id = await shop.held()
    await shop.decide(request_id, arguments_version=0)
    with pytest.raises(EditRefusedError) as late:
        await shop.correct(request_id, person=1, amount=80)
    assert late.value.status == 409
    await asyncio.wait_for(waiting, 15)
    assert shop.sent == [("create_refund", CALL)]


@pytest.mark.parametrize(
    "values",
    [
        {"amount": "80"},
        {"amount": True},
        {"amount": 80.5},
        {"amount": -1},
        {"amount": None},
        {"amount": [80]},
        {"amount": float("nan")},
        {"order": "B-1"},
        {"order": "A-1\n; drop"},
        {"speed": "FAST"},
        {"speed": "ｆast"},
        {"extra": 1},
        {"_preloop_source": "claude_code"},
        {"justification": "x"},
        {"am\u200bount": 80},
        {"note": "a\x00b"},
        {"note": "\ud800"},
        {"note": "x" * 2001},
        {"note": "x" * 5_000_000},
        {"items": {"a": 1}},
        {"items": ["text"]},
        {"password": "hunter2"},
    ],
    ids=lambda value: ascii(value)[:30],
)
async def test_what_the_definition_does_not_allow_is_refused(
    shop: Shop, values: dict[str, Any]
) -> None:
    """Extra fields, wrong types, tricks with names and very large values."""
    waiting, request_id = await shop.held()
    with pytest.raises(EditRefusedError):
        await shop.correct(request_id, **values)
    row = shop.row(request_id)
    assert row.status == "pending" and row.tool_args == {**CALL}
    assert not row.argument_edits and not row.responses
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    assert shop.sent == []


async def test_unicode_and_removed_arguments_run_as_written(shop: Shop) -> None:
    """The value that was approved is the value that is sent."""
    note = "Grüße, 退款 👩‍💻 \u202e\n  two  spaces"
    waiting, request_id = await shop.held()
    await shop.decide(
        request_id,
        arguments_version=0,
        edited_arguments={"note": note},
        removed_arguments=["account"],
    )
    await asyncio.wait_for(waiting, 15)
    assert shop.sent == [
        ("create_refund", {"order": "A-1", "amount": 120, "note": note})
    ]


async def test_a_required_argument_cannot_be_removed(shop: Shop) -> None:
    """Leaving out what the tool needs is not a valid call."""
    waiting, request_id = await shop.held()
    with pytest.raises(EditRefusedError, match="order"):
        await shop.decide(request_id, arguments_version=0, removed_arguments=["order"])
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


async def test_a_person_who_may_not_decide_cannot_edit(shop: Shop) -> None:
    """The edit needs the same permission as the approval."""
    shop.workflow(approver_user_ids=[shop.people[0]])
    waiting, request_id = await shop.held()
    with pytest.raises(Exception) as refused:  # noqa: PT011, B017
        await shop.correct(request_id, person=1, amount=80)
    assert not isinstance(refused.value, AssertionError)
    row = shop.row(request_id)
    assert row.tool_args["amount"] == 120 and not row.argument_edits
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


@pytest.mark.parametrize("change", ["deny", "route", "halt", "disabled"])
async def test_the_rules_are_read_again_when_it_runs(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A rule that changed after the approval still counts."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, request_id = await shop.held()
    await asyncio.wait_for(waiting, 15)
    await shop.correct(request_id, amount=80)
    if change == "deny":
        shop.rule("deny", "args.amount == 80", priority=1)
    elif change == "route":
        shop.rule(
            "require_approval",
            "args.amount == 80",
            priority=1,
            approval_workflow_id=shop.strict_id,
        )
    elif change == "halt":
        monkeypatch.setattr(
            shop.server, "_halt_dispatch_denial", AsyncMock(return_value="halted")
        )
    else:
        with Session(shop.engine) as db:
            db.get(models.ToolConfiguration, shop.config_id).is_enabled = False
            db.commit()
    await shop.status(request_id)
    await shop.status(request_id)
    assert shop.sent == []
    assert len(shop.rows()) == 1


async def test_a_failed_correction_is_not_sent_again(shop: Shop) -> None:
    """The upstream refused it. That was the one run."""

    async def fail(*_: Any) -> Any:
        raise RuntimeError("upstream is down")

    shop.answer = fail
    waiting, request_id = await shop.held()
    await shop.correct(request_id, amount=80)
    result = await asyncio.wait_for(waiting, 15)
    assert result.is_error is True
    await shop.status(request_id)
    assert len(shop.sent) == 1


async def test_every_other_path_is_closed(shop: Shop) -> None:
    """A gate that nobody taught about corrections offers none."""
    from preloop.services.approval_helper import require_approval

    waiting = asyncio.create_task(
        require_approval(
            tool_name="create_refund",
            tool_source="mcp",
            account_id=str(shop.account_id),
            arguments=dict(CALL),
            workflow_id=str(shop.workflow_id),
        )
    )
    request_id = await asyncio.wait_for(shop.opened.get(), 15)
    assert shop.row(request_id).edit_refusal == approval_edit.NO_PATH
    with pytest.raises(EditRefusedError) as closed:
        await shop.correct(request_id, amount=80)
    assert closed.value.code == "edit_not_offered"
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


async def test_a_call_of_a_code_mode_program_is_never_held(shop: Shop) -> None:
    """It is refused instead, so no request of it can be corrected."""
    tools = await shop.server.list_tools(run_middleware=False)
    [tool] = [tool for tool in tools if tool.name == "create_refund"]
    entry = CodeEntry(
        "id",
        tool.name,
        tool.name,
        "Shop",
        str(shop.server_id),
        tool,
        "read",
        tool.name,
    )
    shop.caller.code_mode = True
    result = await asyncio.wait_for(
        shop.server.call_tool(tool.name, dict(CALL), _code_child=(entry, str(uuid4()))),
        15,
    )
    assert result.is_error is True and "approval" in said(result)
    assert shop.opened.empty() and shop.sent == []


@pytest.mark.parametrize(
    "values, reason",
    [
        ({"status": "approved"}, approval_edit.NOT_PENDING),
        ({"tool_name": "ask_user"}, approval_edit.OWN_FORM),
        ({"tool_name": "owner_consent"}, approval_edit.OWN_FORM),
        ({"item_kind": "question"}, approval_edit.OWN_FORM),
        ({"rule_context": {"agent_plan": {"id": 1}}}, approval_edit.OWN_FORM),
        ({"rule_context": {"tool_args_redacted": True}}, approval_edit.INCOMPLETE),
        ({"rule_context": {"reference_only": True}}, approval_edit.INCOMPLETE),
        ({"rule_context": {"has_held_content": True}}, approval_edit.INCOMPLETE),
        ({"tool_args": None}, approval_edit.INCOMPLETE),
        ({"rule_context": {"tool_set_caller": {"id": 1}}}, approval_edit.TOOL_SET),
        ({"rule_context": {"caller_stopped_at": "now"}}, approval_edit.CALLER_GONE),
        ({"rule_context": {"original_call_only": True}}, approval_edit.NO_PATH),
        ({"external_url": "https://example.com"}, approval_edit.OTHER_SERVICE),
        ({"tool_args": {"password": "example"}}, approval_edit.HIDDEN_VALUE),
        ({"edit_binding": None}, approval_edit.NO_PATH),
        ({"edit_binding": {"via": "elsewhere"}}, approval_edit.NO_PATH),
        (
            {"edit_binding": approval_edit.not_offered(approval_edit.HOOK_CANNOT)},
            approval_edit.HOOK_CANNOT,
        ),
    ],
)
async def test_the_request_says_why_it_cannot_be_edited(
    values: dict[str, Any], reason: str
) -> None:
    """One fact is enough to close editing, whatever the path allowed."""
    request = {
        "status": "pending",
        "tool_name": "create_refund",
        "tool_args": dict(CALL),
        "rule_context": {},
        "edit_binding": {"via": approval_edit.VIA_MCP},
    }
    assert approval_edit.edit_refusal(SimpleNamespace(**request)) is None
    assert (
        approval_edit.edit_refusal(SimpleNamespace(**{**request, **values})) == reason
    )


async def test_async_retry_after_disconnect_runs_once(shop: Shop) -> None:
    """An identical retry owns the decision even when a poll arrives later."""
    shop.workflow(async_approval_enabled=True)
    waiting, request_id = await shop.held()
    await asyncio.sleep(0.2)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await shop.decide(request_id)
    result = await asyncio.wait_for(shop.call(), 10)
    assert "refunded 120" in said(result)
    assert (await shop.status(request_id))["execution"] == "handled_by_original_call"
    assert shop.sent == [("create_refund", CALL)]
    assert len(shop.rows()) == 1


async def test_overlapping_async_checks_run_once(shop: Shop) -> None:
    """Two pending checks release the lock so the vote and one replay can win."""
    shop.workflow(async_approval_enabled=True, blocking_wait_seconds=1)
    waiting, request_id = await shop.held()
    pending = said(await asyncio.wait_for(waiting, 5))
    assert "Nothing will wake you up" in pending
    assert "Do not finish your turn" in pending
    assert "get_approval_status" in pending
    shop.workflow(blocking_wait_seconds=10)
    tool = await shop.server.get_tool("get_approval_status")
    contexts = [AsyncMock(), AsyncMock()]
    checks = [
        asyncio.create_task(tool.fn(request_id=str(request_id), ctx=ctx))
        for ctx in contexts
    ]
    await asyncio.sleep(0.5)
    assert all(ctx.report_progress.await_count for ctx in contexts)
    assert not any(check.done() for check in checks)
    await asyncio.wait_for(shop.decide(request_id), 3)
    replies = await asyncio.wait_for(asyncio.gather(*checks), 6)
    assert all(
        json.loads(reply)["status"] in {"approved", "executing"} for reply in replies
    )
    assert "refunded 120" in json.dumps((await shop.status(request_id))["tool_result"])
    assert shop.sent == [("create_refund", CALL)]
