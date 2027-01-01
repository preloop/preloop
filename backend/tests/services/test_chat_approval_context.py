"""Exercise the approval messages delivered by each chat provider."""

import json
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from preloop.models import models
from preloop.services.approval_service import ApprovalService
from preloop.services.chat_worker import _approval_prompt, _other_recipients
from preloop.services.event_webhooks import approval_shim, outbox
from preloop.services.runner_flow_consent_context import runner_flow_summary
from preloop.services.slack_approvals import approval_message, settings
from preloop.utils.encryption import encrypt_value

REQUEST_ID = UUID("00000000-0000-4000-8000-000000000001")
REVIEW_URL = f"https://app.example.com/console/approval/{REQUEST_ID}"
RUNNER_SUMMARY = (
    'Allow flow "Daily review" to run Claude Code (sonnet) '
    "on laptop.example.com (macOS)? Started manually by reviewer."
)
RUNNER_ROWS = {
    "Runner": "laptop.example.com · macOS",
    "Harness and model": "Claude Code · sonnet",
    "Flow": "Daily review",
    "Triggered by": "Started manually by reviewer",
    "Push and publish": "No repository publication configured",
    "Time limit": "30m",
}
RUNNER_CONTEXT = {
    "runner": {
        "name": "laptop.example.com",
        "device": {"hostname": "laptop.example.com", "os": "macOS"},
    },
    "harness": "Claude Code",
    "model": "sonnet",
    "flow": {"name": "Daily review"},
    "trigger": {"kind": "manual", "label": "Started manually by reviewer"},
    "publication": {"label": "No repository publication configured"},
    "limits": {"timeout_seconds": 1800},
}
DELIVERIES = [
    ("mattermost", "bot"),
    ("teams", "bot"),
    ("discord", "bot"),
    ("slack", "bot"),
    ("mattermost", "webhook"),
    ("teams", "webhook"),
    ("slack", "webhook"),
]


async def render(
    provider: str,
    delivery: str,
    data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Capture a bot prompt, Slack message or the queued webhook payload."""
    monkeypatch.setattr(settings, "preloop_url", "https://app.example.com")
    if delivery == "bot" and provider != "slack":
        connection = models.ChatConnection(
            provider=provider,
            workspace_id="fixture-workspace",
            credentials_encrypted=encrypt_value(
                json.dumps({"bot_token": "fixture", "verification_secret": ""})
            ),
        )
        return _approval_prompt(connection, REQUEST_ID, data)

    workflow = models.ApprovalWorkflow(
        approval_type="standard",
        channel_configs={provider: {"url": "https://hooks.example.com/approvals"}},
    )
    request = models.ApprovalRequest(
        id=REQUEST_ID,
        status="pending",
        approval_workflow=workflow,
        requested_at=datetime(2026, 1, 1),
        approval_token="fixture-token",
        **data,
    )
    if delivery == "bot":
        from preloop.services.slack_approvals import slack_requester

        return approval_message(
            request,
            REQUEST_ID,
            [],
            requester=slack_requester(AsyncMock(), request, None),
        )[0]

    enqueue = AsyncMock(return_value=outbox.EnqueueResult(REQUEST_ID, [], 1, 0))
    monkeypatch.setattr(outbox, "enqueue_raw_delivery_async", enqueue)
    monkeypatch.setattr(approval_shim, "sync_shim_endpoint_async", AsyncMock())
    service = ApprovalService(AsyncMock(), "https://app.example.com")
    assert await service.post_webhook_notification(request, workflow)
    return enqueue.call_args.kwargs["payload"]


def body(provider: str, delivery: str, message: Any) -> str:
    """Read the visible headline and details in delivery order."""
    if provider == "slack":
        lines = []
        for block in message["blocks"]:
            if "text" in block:
                lines.append(block["text"]["text"])
            if block["type"] == "rich_text":
                lines.extend(
                    text["text"]
                    for element in block["elements"]
                    for text in element["elements"]
                )
            fields = iter(block.get("fields", []))
            if delivery == "bot" and "Asked by " in message["text"]:
                lines.extend(field["text"] for field in fields)
            else:
                lines.extend(
                    f"{label['text']}: {value['text']}"
                    for label, value in zip(fields, fields, strict=False)
                )
            if block["type"] == "context":
                lines.extend(
                    element["text"].strip("*") for element in block["elements"]
                )
        return "\n".join(lines)
    if (provider, delivery) == ("teams", "webhook"):
        blocks = message["attachments"][0]["content"]["body"]
        return (
            blocks[0]["text"]
            + "\n"
            + "\n".join(
                f"{fact['title']}: {fact['value']}" for fact in blocks[1]["facts"]
            )
        )
    return message.replace("**", "") if isinstance(message, str) else message["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "delivery"), DELIVERIES)
async def test_runner_approval_context(
    provider: str, delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every delivery opens with the server's ask and includes the console rows."""
    message = await render(
        provider,
        delivery,
        {
            "summary": runner_flow_summary(RUNNER_CONTEXT),
            "tool_name": "run_flow_on_runner",
            "rule_context": {"runner_flow": RUNNER_CONTEXT},
            "tool_args": {"runner_id": "internal-runner-id"},
        },
        monkeypatch,
    )
    visible = body(provider, delivery, message)
    assert visible.splitlines()[0] == RUNNER_SUMMARY
    for label, value in RUNNER_ROWS.items():
        assert f"{label}: {value}" in visible
    wire = json.dumps(message, ensure_ascii=False)
    assert REVIEW_URL in wire
    assert "internal-runner-id" not in wire


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "delivery"), DELIVERIES)
async def test_tool_approval_context(
    provider: str, delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Show the requester, rule and bounded redacted operands on every path."""
    message = await render(
        provider,
        delivery,
        {
            "managed_agent_name": "Review @agent",
            "tool_name": "update_record",
            "tool_args": {
                "record": "sample-" + "x" * 8000,
                "api_key": "fixture-secret-value",
                "prompt": "private instructions",
                "fileContents": "private file contents",
                "branch": "sk-fixturecredential0123456789",
            },
            "rule_context": {
                "rule_name": "Sensitive record",
                "explanation": "Changes require a reviewer.",
                "expression_type": "cel",
                "expression": (
                    'args.record != "" && args.api_key != "" && '
                    'args.prompt != "" && args.fileContents != "" && args.branch != ""'
                ),
            },
        },
        monkeypatch,
    )
    visible = body(provider, delivery, message)
    mention = "@\u200b" if provider == "mattermost" else "@"
    if (provider, delivery) == ("slack", "bot"):
        assert visible.startswith("Update record\nAsked by Review @agent")
        assert "record\nsample-" in visible
        assert "Rule\nSensitive record" in visible
        assert "Why\nChanges require a reviewer." in visible
    else:
        assert (
            visible.splitlines()[0]
            == f"Review {mention}agent wants to run update_record"
        )
        assert "record:" in visible
        assert "Rule: Sensitive record" in visible
        assert "Explanation: Changes require a reviewer." in visible
    assert "sample-" in visible and "…" in visible
    assert "REDACTED" in visible
    wire = json.dumps(message, ensure_ascii=False)
    assert "fixture-secret-value" not in wire
    assert "private instructions" not in wire
    assert "private file contents" not in wire
    assert "sk-fixturecredential0123456789" not in wire
    assert "x" * 500 not in wire
    assert REVIEW_URL in wire
    if provider == "discord":
        assert len(message) <= 2000


@pytest.mark.asyncio
async def test_bot_uses_api_key_attribution_without_a_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Older requests can still show the key and a short target preview."""
    message = await render(
        "teams",
        "bot",
        {
            "tool_name": "read_record",
            "api_key": {"name": "Automation key"},
            "tool_args": {"record": "sample-record", "body": "private content"},
        },
        monkeypatch,
    )
    assert "API key Automation key wants to run read_record" in message
    assert "record: sample-record" in message
    assert "private content" not in message
    assert "Rule:" not in message


@pytest.mark.asyncio
@pytest.mark.parametrize("runner_snapshot", [False, True])
async def test_slack_question_keeps_prompt_with_answer_action(
    runner_snapshot: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question stays together after any caller or runner information."""
    message = await render(
        "slack",
        "bot",
        {
            "tool_name": "ask_user",
            "managed_agent_name": "Review agent",
            "tool_args": {"question": "Which option?", "options": ["Sample option"]},
            "rule_context": {"runner_flow": RUNNER_CONTEXT}
            if runner_snapshot
            else None,
        },
        monkeypatch,
    )
    lines = body("slack", "bot", message).splitlines()
    preceding = "Time limit: 30m" if runner_snapshot else "Tool: ask_user"
    assert lines.index("Which option?") == lines.index(preceding) + 1
    assert "1. Sample option" in lines
    assert not any(line.startswith("Arguments:") for line in lines)
    assert [action["action_id"] for action in message["blocks"][-1]["elements"]] == [
        "answer",
        "decline",
        "open",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "delivery"), DELIVERIES)
@pytest.mark.parametrize("reference_only", [False, True])
async def test_unconditional_arguments(
    provider: str, delivery: str, reference_only: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preview ordinary fields and suppress content and reference-record values."""
    args = {
        "color": "blue",
        "value": 42,
        "active": False,
        "object_type": {"parts": [{"kind": "tag", "body": "hidden content"}]},
    }
    if reference_only:
        args = {"_preloop_reference": True, "kept": args}
    message = await render(
        provider, delivery, {"tool_name": "save_tag", "tool_args": args}, monkeypatch
    )
    visible = body(provider, delivery, message)
    assert "hidden content" not in visible
    if reference_only:
        assert "reference only" in visible and "blue" not in visible
    elif (provider, delivery) == ("slack", "bot"):
        assert "*color*\nblue" in visible
        assert "*value*\n42" in visible and "*active*\nfalse" in visible
        assert '"kind": "tag"' in visible
    else:
        assert "color: blue" in visible
        assert "value: 42" in visible and "active: false" in visible
        assert '"kind":"tag"' in visible


INCOMPLETE_WARNING = (
    "Preloop could not work out every request in this code, "
    "so read it before approving."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["slack", "mattermost"])
@pytest.mark.parametrize("delivery", ["webhook", "bot"])
async def test_partial_requests_in_chat(
    provider: str, delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warning survives a long list and the diagnostic stays in the audit."""
    reading = {
        "complete": False,
        "requests": [{"method": "POST", "path": "/graphql", "resolved": True}] * 64,
        "reason": "computed call on line 4",
    }
    message = await render(
        provider,
        delivery,
        {
            "tool_name": "execute",
            "tool_args": {"code": "snippet"},
            "rule_context": {"code_inspection": reading},
        },
        monkeypatch,
    )
    visible = body(provider, delivery, message)
    assert visible.index("POST /graphql") < visible.index(INCOMPLETE_WARNING)
    assert "computed call" not in visible


def test_inspected_requests_precede_arguments_and_respect_redaction() -> None:
    from preloop.services.chat_approval_context import approval_context

    ctx = {
        "code_inspection": {
            "complete": False,
            "requests": [{"method": "PUT", "path": "/zones/demo", "resolved": True}],
        }
    }
    headline, rows = approval_context(
        tool_name="execute", tool_args={"code": "snippet"}, rule_context=ctx
    )
    assert "wants to run execute" in headline
    assert rows.index(("Requests", f"PUT /zones/demo\n{INCOMPLETE_WARNING}")) < next(
        i for i, row in enumerate(rows) if row[0] == "Code"
    )
    ctx["code_inspection"]["reason"] = "computed call on line 4"
    _, rows = approval_context(
        tool_name="execute", tool_args={"code": "snippet"}, rule_context=ctx
    )
    assert dict(rows)["Requests"] == f"PUT /zones/demo\n{INCOMPLETE_WARNING}"
    for args, context in [
        ({"_preloop_reference": True}, ctx),
        ({"code": "…"}, {**ctx, "tool_args_redacted": True}),
    ]:
        _, rows = approval_context(
            tool_name="execute", tool_args=args, rule_context=context
        )
        assert "Requests" not in dict(rows)


def test_slack_bounds_and_literal_fields() -> None:
    """A large call fits Slack limits and preserves the final actions and deadline."""
    request = models.ApprovalRequest(
        id=REQUEST_ID,
        status="pending",
        expires_at=datetime(2099, 1, 1),
        managed_agent_name="📦" * 100,
        tool_name="update_record",
        server_name="Records",
        tool_args={
            **{f"field_{i}": "📦" * 2000 for i in range(60)},
            "id": "<!channel>",
        },
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, pending = approval_message(
        request, REQUEST_ID, [], asked="Also asked: Review team"
    )
    assert pending
    blocks = message["blocks"]
    assert blocks[0]["type"] == "header"
    assert len(blocks[0]["text"]["text"].encode("utf-16-le")) <= 300
    assert len(blocks) <= 50
    fields = [b["fields"] for b in blocks if "fields" in b]
    assert any(
        element == {"type": "text", "text": "<!channel>"}
        for block in blocks
        if block["type"] == "rich_text"
        for section in block["elements"]
        for element in section["elements"]
    )
    assert sum("2,000 characters" in str(block) for block in blocks) == 7
    assert blocks[-1]["elements"][0]["action_id"] == "review"
    assert all(len(group) <= 10 for group in fields)
    assert all(
        len(f["text"].encode("utf-16-le")) <= 4000 for group in fields for f in group
    )
    assert all(
        len(b["text"]["text"].encode("utf-16-le")) <= 6000
        for b in blocks
        if "text" in b
    )
    assert "53 more arguments" in str(blocks)
    assert "<!date^" in str(blocks)
    deadline = next(b for b in blocks if "<!date^" in str(b))
    assert deadline["elements"][0] == {
        "type": "plain_text",
        "text": "Also asked: Review team",
    }
    assert [b.get("style") for b in blocks[-1]["elements"]] == [
        "primary",
        "danger",
        None,
    ]


def test_teams_bot_card_uses_safe_argument_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Private Teams deliveries attach the same withheld values and review URL."""
    monkeypatch.setattr(settings, "preloop_url", "https://app.example.com")
    presentation: dict[str, Any] = {}
    _approval_prompt(
        models.ChatConnection(provider="teams"),
        REQUEST_ID,
        {"tool_name": "save_record", "tool_args": {"body": "private text", "id": 4}},
        presentation=presentation,
    )
    card = presentation["card"]["content"]
    assert card["type"] == "AdaptiveCard"
    assert {"title": "body", "value": "hidden, open in Preloop"} in card["body"][1][
        "facts"
    ]
    assert [a["url"] for a in card["actions"]] == [
        REVIEW_URL + "?action=approve",
        REVIEW_URL + "?action=decline",
        REVIEW_URL,
    ]
    assert "private text" not in str(presentation)


def test_other_recipients_bound_and_exclude_viewer() -> None:
    """A sole recipient gets no line and a large audience keeps five names."""
    labels = {UUID(int=i): f"Reviewer {i}" for i in range(7)}
    assert _other_recipients({REQUEST_ID: "Reviewer"}, REQUEST_ID) == ""
    assert _other_recipients(labels, UUID(int=1)) == (
        "Also asked: Reviewer 0, Reviewer 2, Reviewer 3, Reviewer 4, Reviewer 5 and others"
    )


@pytest.mark.parametrize("provider", ["mattermost", "discord", "teams"])
def test_private_approval_recipient_and_expiry_notice(provider: str) -> None:
    """Show the private recipients and deadline in the actual provider format."""
    connection = models.ChatConnection(
        provider=provider,
        credentials_encrypted=encrypt_value(
            json.dumps({"bot_token": "fixture", "verification_secret": ""})
        ),
    )
    presentation: dict[str, Any] = {}
    text = _approval_prompt(
        connection,
        REQUEST_ID,
        {
            "tool_name": "read_record",
            "chat_recipient_context": "Also asked: Review team",
            "expires_at": "2026-01-01T12:00:00Z",
        },
        presentation=presentation,
    )
    notice = "Also asked: Review team\nExpires 2026-01-01T12:00:00Z"
    assert notice in text
    if provider == "teams":
        assert presentation["card"]["content"]["body"][-1]["text"] == notice


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "delivery"), DELIVERIES)
async def test_intent_before_arguments(
    provider: str, delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Show the agent's statement separately from the generated summary."""
    payload = await render(
        provider,
        delivery,
        {
            "tool_name": "query",
            "summary": "Allow query?",
            "agent_reasoning": "Check remaining capacity",
            "tool_args": {"region": "west"},
        },
        monkeypatch,
    )
    text = body(provider, delivery, payload)
    assert text.index("Check remaining capacity") < text.index("west")


def test_sql_statements_before_query() -> None:
    from preloop.services.chat_approval_context import approval_context

    ctx = {
        "sql_inspection": {
            "complete": True,
            "statements": [{"kind": "UPDATE", "relations": ["sales.orders"]}],
        }
    }
    args = {"query": "UPDATE sales.orders SET x=1"}
    _, rows = approval_context(
        tool_name="execute_sql", tool_args=args, rule_context=ctx
    )
    assert rows[-2:] == [
        ("Statements", "UPDATE sales.orders"),
        ("query", args["query"]),
    ]
    for key in ["reference_only", "tool_args_redacted"]:
        _, rows = approval_context(
            tool_name="execute_sql", tool_args=args, rule_context={**ctx, key: True}
        )
        assert "Statements" not in dict(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "delivery"), DELIVERIES)
@pytest.mark.parametrize("tool", ["update_record", "ask_user"])
async def test_chat_signed_in_member(
    provider: str, delivery: str, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slack keeps the recorded caller. Other shared providers omit the member."""
    for member in ("Member A", "Member B"):
        caller = f"Example client, signed in as {member}"
        message = await render(
            provider,
            delivery,
            {
                "managed_agent_name": caller,
                **(
                    {
                        "agent": {"name": "Example client"},
                        "is_question": tool == "ask_user",
                    }
                    if delivery == "bot" and provider != "slack"
                    else {}
                ),
                "tool_name": tool,
                "tool_args": {"question": "Continue?"} if tool == "ask_user" else {},
            },
            monkeypatch,
        )
        assert "Example client" in body(provider, delivery, message)
        if provider == "slack":
            assert caller in message["text"]
            assert caller in body(provider, delivery, message)
        else:
            assert member not in str(message)


def test_private_review_keeps_the_signed_in_member_once() -> None:
    """Keep the caller on the private Slack message and its review modal."""
    from preloop.services.slack_approvals import review_modal

    label = "Example client, signed in as Member A"
    request = models.ApprovalRequest(
        id=REQUEST_ID,
        status="pending",
        managed_agent_name=label,
        tool_name="update_record",
        tool_args={},
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, _ = approval_message(request, REQUEST_ID, [], requester="Member A")
    modal = review_modal(request, "receipt", None, "Member A")
    assert f"Asked by {label}" in message["text"]
    assert f"Asked by {label}" in str(modal["blocks"])


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["bot", "webhook"])
async def test_slack_runner_caller(
    monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    """The runner's summary and the recorded caller survive compact previews."""
    caller = "Example client, signed in as Member A"
    message = await render(
        "slack",
        delivery,
        {
            "managed_agent_name": caller,
            "tool_name": "run_flow_on_runner",
            "rule_context": {"runner_flow": RUNNER_CONTEXT},
            "tool_args": {},
        },
        monkeypatch,
    )
    assert caller in message["text"]
    assert caller in body("slack", delivery, message)


def test_slack_separate_requester() -> None:
    """Combine the authorized member with a plain label exactly once."""
    request = models.ApprovalRequest(
        id=REQUEST_ID,
        status="pending",
        managed_agent_name="Example client",
        tool_name="update_record",
        tool_args={},
        approval_workflow=models.ApprovalWorkflow(approval_type="standard"),
    )
    message, _ = approval_message(request, REQUEST_ID, [], requester="Member A")
    assert message["text"].splitlines()[1] == (
        "Asked by Example client, signed in as Member A"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "delivery"), DELIVERIES)
async def test_batch_summary_before_argument_preview(
    provider: str, delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Summarize permitted amounts without recovering withheld message content."""
    message = await render(
        provider,
        delivery,
        {
            "tool_name": "refund",
            "tool_args": {
                "currency": "USD",
                "items": [
                    {"amount": amount, "memo": "Adjustment " * 40}
                    for amount in [32, 45, 91, 120, 840, 180, 90, 4200]
                ],
                "body": {"items": [{"amount": 9999}]},
            },
        },
        monkeypatch,
    )
    visible = body(provider, delivery, message)
    assert "8 items" in visible
    assert "Total 5598 USD" in visible
    assert "Highest 4200 USD" in visible
    for amount in [32, 45, 91, 120, 840, 180, 90, 4200]:
        assert f"{amount} USD" in visible
    assert "9999" not in visible


def test_chat_batch_amounts() -> None:
    """Keep decimal precision, field identity, extrema and omission counts."""
    from preloop.services.chat_approval_context import approval_context

    def summary(items: list[dict[str, Any]]) -> str:
        _, rows = approval_context(
            tool_name="refund", tool_args={"currency": "USD", "items": items}
        )
        return dict(rows)["Batch amounts"]

    items = [{"amount_minor": i} for i in range(1, 32)]
    line = summary(items[:30])
    assert "amount_minor" in line and "Total 465 USD" in line
    assert "not listed" not in line
    line = summary(items)
    assert "Total 496 USD" in line and "Highest 31 USD" in line
    assert "Lowest 1 USD" in line and "1 distinct amount not listed" in line
    line = summary([{"amount": 0.1}, {"amount": "0.10"}, {"amount": 0.2}])
    assert "2 × 0.10 USD" in line and "Total 0.40 USD" in line
    for other in ({"amount": 40, "currency": "EUR"}, {"amount_minor": 40}):
        assert "Total" not in summary([{"amount": 5}, other])
    line = summary(
        [
            {"amount": 45, "currency": "USD", "unit": "cents"},
            {"amount": 45, "currency": "USD", "unit": "dollars"},
        ]
    )
    assert "cents" in line and "dollars" in line and "Total" not in line
    line = summary([{"amount": 5}, {"amount": "[REDACTED:number]"}, {}])
    assert "2 items have no readable amount" in line and "Total" not in line


def test_no_chat_batch_from_withheld_arguments() -> None:
    """Only content allowed on the channel can feed the amount summary."""
    from preloop.services.chat_approval_context import approval_context

    for context in ({"reference_only": True}, {"tool_args_redacted": True}):
        _, rows = approval_context(
            tool_name="refund",
            rule_context=context,
            tool_args={"items": [{"amount": 45}], "Batch amounts": "untrusted"},
        )
        assert "Batch amounts" not in dict(rows)


def test_chat_batch_uses_whole_labels_within_budget() -> None:
    """Preserve both ends of a long list and count every omitted value."""
    from preloop.services.approval_batches import chat_batch_summary

    items = [{"amount": str(i) + "0" * 40} for i in range(1, 31)]
    line = chat_batch_summary({"currency": "USD", "items": items})
    assert len(line) <= 1000
    assert "Total " in line and "Highest " in line and "Lowest " in line
    labels = [
        part
        for part in line.split(" · ")
        if part[:1].isdigit() and part.endswith(" USD")
    ]
    assert f"{30 - len(labels)} distinct amounts not listed" in line
    assert labels[-1] == items[0]["amount"] + " USD"


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["webhook", "bot"])
async def test_complete_slack_requests_keep_full_budget(
    delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A complete list longer than 1,500 units still fits in Slack."""
    requests = [
        {"method": "GET", "path": f"/projects/demo/jobs/{i}", "resolved": True}
        for i in range(63)
    ]
    requests.append({"method": "PUT", "path": "/jobs/final", "resolved": True})
    message = await render(
        "slack",
        delivery,
        {
            "tool_name": "execute",
            "tool_args": {"code": "snippet"},
            "rule_context": {
                "code_inspection": {"complete": True, "requests": requests}
            },
        },
        monkeypatch,
    )
    visible = body("slack", delivery, message)
    assert "PUT /jobs/final" in visible
    assert INCOMPLETE_WARNING not in visible
