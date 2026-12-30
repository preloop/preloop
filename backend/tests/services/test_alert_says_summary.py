"""An approval alert says when it is not the whole call.

``CASES`` repeats the comparison cases of the phone apps
(``NotificationShowsAllTests`` on iOS, ``NotificationShowsAllTest`` on
Android), so that a yes from the server is a yes in both apps.
"""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from preloop.models import models
from preloop.services.approval_review import Excerpt, Review
from preloop.services.approval_service import ApprovalService
from preloop.services.push_notifications.fcm_service import _send_fcm_sync
from preloop.services.push_notifications.notification_payloads import (
    PUSH_PAYLOAD_BUDGET_BYTES,
    NotificationPayloadBuilder,
    payload_size,
)
from preloop.services.push_notifications.test_send import build_test_payload
from preloop.services.push_notifications.whole_call import (
    SUMMARY_NOTE,
    shows_whole_call,
)

HIDING = '{"command":"echo script: rm -rf ~","script":"rm -rf ~"}'
SWITCH = '{"command":"ls","force":true,"depth":2}'
BASH = "Bash · Release prep"

# Arguments, tool, subtitle, body, whether that is the whole call.
CASES: list[tuple[str, str, str, str, bool]] = [
    # Left out, cut or replaced by a sentence.
    ('{"command":"ls","script":"rm -rf ~"}', "Bash", BASH, "command: ls", False),
    (
        '{"command":"ls","script":"rm -rf ~"}',
        "Bash",
        BASH,
        "command: ls | script: rm -rf...",
        False,
    ),
    ('{"command":"ls"}', "Bash", BASH, "List the files in this folder", False),
    (
        '{"command":"ls","script":"rm -rf ~"}',
        "Bash",
        BASH,
        "command: ls" + "\n" * 30 + " | script: rm -rf ~",
        False,
    ),
    (
        '{"command":"ls","script":"rm -rf ~","_preloop_source":"claude_code"}',
        "Bash",
        BASH,
        "command: ls | script: rm -rf ~",
        True,
    ),
    # Written inside the value of another argument.
    (HIDING, "Bash", BASH, "command: echo script: rm -rf ~", False),
    (HIDING, "Bash", BASH, "command: echo script: rm -rf ~ | script: rm -rf ~", True),
    ('{"a":"1","z":"x a=1"}', "Bash", BASH, "z=x a=1", False),
    ('{"a":"1","b":"x a=1","c":"y b=x a=1"}', "Bash", BASH, "c=y b=x a=1, a=1", False),
    ('{"command":"echo Bash"}', "Bash", "Release prep", "command: echo Bash", False),
    ('{"command":"ls"}', "Bash", "", "Allow Bash with command=ls?", True),
    # A switch, as Python writes it.
    (SWITCH, "Bash", BASH, "command: ls | force: True | depth: 2", True),
    (SWITCH, "Bash", "", "Allow Bash with command=ls, force=True, depth=2?", True),
    (SWITCH, "Bash", BASH, "command: ls | force: False | depth: 2", False),
    (SWITCH, "Bash", BASH, "command: ls | force: True | depth: 20", False),
    (SWITCH, "Bash", BASH, "command: ls | force: True | max_depth: 2", False),
    (SWITCH, "Bash", BASH, "command: LS | force: True | depth: 2", False),
    # The tool's name.
    ("{}", "send_invoice", "Send Invoice · Release prep", "", True),
    ("{}", "send_invoice", "send_invoice", "", True),
    ("{}", "WebFetch", "Webfetch · Release prep", "", True),
    ("{}", "mcp__x2y", "Mcp  X2Y", "", True),
    ("{}", "send_invoice", "Send Invoices · Release prep", "", False),
    ("{}", "send_invoice", "Send", "", False),
    ("{}", "Request", "Release prep", "", False),
    # A secret, a hidden character, more than the phone draws.
    ('{"api_key":"fixture"}', "Bash", BASH, "api_key: fixture", False),
    ('{"max_tokens":4096}', "Bash", BASH, "max_tokens: 4096", True),
    ('{"command":"ls \\u202e"}', "Bash", BASH, "command: ls \u202e", False),
    ('{"command":"ls \\u202e"}', "Bash", BASH, "command: ls \\u{202E}", True),
    ('{"command":"ls"}', "Bash", "Bash · Release\u202e", "command: ls", False),
    ('{"command":"ls"}', "Bash", BASH, "command: ls | " + "x" * 300, False),
    # Only the server knows these are not what the agent sent, or that the
    # apps write them in another way than Python.
    ('{"note":"***REDACTED***"}', "Bash", BASH, "note: ***REDACTED***", False),
    ('{"tags":["a"]}', "Bash", BASH, "tags: ['a']", False),
    ('{"ratio":1e+30}', "Bash", BASH, "ratio: 1e+30", False),
    ('{"ratio":0.5}', "Bash", BASH, "ratio: 0.5", True),
]


@pytest.mark.parametrize(("arguments", "tool", "subtitle", "body", "shown"), CASES)
def test_the_server_agrees_with_the_apps(
    arguments: str, tool: str, subtitle: str, body: str, shown: bool
) -> None:
    assert (
        shows_whole_call(
            tool_name=tool,
            arguments=json.loads(arguments),
            title="New Approval Request",
            subtitle=subtitle,
            body=body,
        )
        is shown
    )


def _payload(**values: Any) -> dict[str, Any]:
    return NotificationPayloadBuilder.new_approval_request(
        **{"request_id": "request-id", "tool_name": "pay", **values}
    )


@pytest.mark.parametrize(
    "values",
    [
        {"summary": "Pay 25 EUR to Example Ltd", "tool_args": {"amount": 25}},
        {"summary": "x" * 401},
        {"summary": "Allow pay with to=Jane", "tool_args": {"to": "Jane", "n": 1}},
        {"tool_args": {"path": "a" * 60}},
        {"tool_args": {"path": "a", "content": "b"}},
        {"tool_args": {"path": "a", "body": "b"}},
        {"tool_args": {"path": "a", "message": "b"}},
        {"tool_args": {f"name_{i}": "x" * 40 for i in range(9)}},
        # A push that does not fit is shortened after it was written.
        {"summary": "漢" * 400, "rule_context": {"rule_name": "規" * 900}},
        # Another transport has no second line, so nothing names the tool.
        {"tool_args": {"path": "a"}, "include_caller_in_title": True},
    ],
)
def test_a_summary_says_so_and_keeps_approve_and_deny(values: dict[str, Any]) -> None:
    payload = _payload(**values)
    alert = payload["aps"]["alert"]
    assert alert["body"].splitlines()[0] == SUMMARY_NOTE
    assert payload["data"]["body"] == alert["body"]
    # The ask is still there, below the note.
    assert len(alert["body"].splitlines()) > 1
    for fields in (payload, payload["data"]):
        assert fields["shows_whole_call"] is False
        assert fields["requires_open"] is False
    assert payload["aps"]["category"] == "APPROVAL_REQUEST"
    assert payload_size(payload) <= PUSH_PAYLOAD_BUDGET_BYTES


@pytest.mark.parametrize(
    "values",
    [
        {"tool_args": {"amount": 25, "to": "Jane"}},
        {"tool_args": {"_preloop_source": "claude_code", "to": "Jane"}},
        {"tool_args": {}},
        {
            "summary": "Allow pay with amount=25, body=hello?",
            "tool_args": {"amount": 25, "body": "hello"},
            "include_caller_in_title": True,
            "agent_name": "Release prep",
        },
    ],
)
def test_a_whole_call_carries_no_note(values: dict[str, Any]) -> None:
    payload = _payload(**values)
    assert SUMMARY_NOTE not in payload["aps"]["alert"]["body"]
    assert payload["shows_whole_call"] is True
    assert payload["data"]["shows_whole_call"] is True


def test_a_read_only_tool_keeps_its_category() -> None:
    payload = _payload(tool_name="read", summary="Read it", tool_args={"path": "a"})
    assert payload["aps"]["category"] == "LOW_RISK_APPROVAL"
    assert payload["shows_whole_call"] is False


def test_the_note_survives_the_smallest_push() -> None:
    """The line is not cut in the middle when hardly any text fits."""
    payload = _payload(tool_name="p" * 1100, summary="漢" * 400)
    assert payload["aps"]["alert"]["body"].startswith(f"{SUMMARY_NOTE}\n")
    assert payload["shows_whole_call"] is False


def test_the_note_comes_before_the_deadline() -> None:
    payload = _payload(
        summary="Pay", tool_args={"to": "Jane"}, timeout_notice="Approved at 10:00."
    )
    body = payload["aps"]["alert"]["body"]
    assert body == f"{SUMMARY_NOTE}\nApproved at 10:00.\nPay"


def test_a_call_the_server_kept_back_only_opens() -> None:
    """The alert carries the masked text, so it cannot show the whole call."""
    payload = _payload(tool_args={"to": "Jane"}, review_required=True)
    assert payload["aps"]["category"] == "REVIEW_APPROVAL"
    assert payload["requires_open"] is True
    assert payload["shows_whole_call"] is False
    assert payload["aps"]["alert"]["body"].startswith(SUMMARY_NOTE)


@pytest.mark.parametrize("excerpt", [Excerpt("card ", "[number]", " sent"), None])
def test_a_policy_hold_is_never_the_whole_call(excerpt: Excerpt | None) -> None:
    """Its text is about the held content; the arguments are not passed on."""
    payload = _payload(
        tool_args={},
        summary="Allow Release agent to run pay?",
        policy_review=Review("Allow Release agent to run pay?", "Cards", "Flagged."),
        excerpt=excerpt,
    )
    assert payload["shows_whole_call"] is False
    assert payload["data"]["shows_whole_call"] is False
    assert payload["aps"]["alert"]["body"].startswith(f"{SUMMARY_NOTE}\n")


def test_an_external_decision_has_nothing_to_summarise() -> None:
    payload = _payload(summary="Pay", external_url="https://pay.example.com/1")
    assert payload["aps"]["alert"]["body"] == "Decide on the external service."
    assert payload["shows_whole_call"] is False


def test_questions_are_unchanged() -> None:
    payload = _payload(
        tool_name="ask_user", tool_args={"question": "Blue?", "options": ["a", "b"]}
    )
    assert payload["aps"]["alert"]["body"] == "Blue?"
    assert "shows_whole_call" not in payload
    assert "shows_whole_call" not in payload["data"]


def test_a_reminder_says_so() -> None:
    payload = NotificationPayloadBuilder.request_expiring_soon("id", "pay", 5)
    assert payload["shows_whole_call"] is False
    assert payload["aps"]["alert"]["body"].splitlines() == [
        SUMMARY_NOTE,
        "Approval request expires in 5 minutes",
    ]


def test_the_test_push_says_so() -> None:
    payload = build_test_payload("approval", "id")
    assert payload["data"]["body"].startswith(SUMMARY_NOTE)
    assert payload["data"]["shows_whole_call"] is False


IOS_TOKEN = "a" * 64
ANDROID_TOKEN = "cXqNs9TgQ1mR2vB3nK4pLd:APA91b" + "Z" * 134


async def _sent(
    method: str, transport: str, request: models.ApprovalRequest
) -> dict[str, Any]:
    """Send one alert down one path and return what the provider or proxy gets."""
    user_id = uuid4()
    ios = transport in ("apns", "ios proxy")
    devices = (
        [user_id],
        [(user_id, IOS_TOKEN, None)] if ios else [],
        [] if ios else [(user_id, ANDROID_TOKEN)],
    )
    loop = MagicMock(run_in_executor=AsyncMock(return_value=devices))
    apns = SimpleNamespace(send_notification=AsyncMock(return_value=(True, 200, None)))
    direct = apns if transport == "apns" else None
    fcm = AsyncMock(return_value={"success": True})
    client = AsyncMock()
    client.post.return_value = MagicMock(
        status_code=200, json=MagicMock(return_value={"success": True})
    )
    http = MagicMock()
    http.return_value.__aenter__ = AsyncMock(return_value=client)
    http.return_value.__aexit__ = AsyncMock(return_value=False)
    push = "preloop.services.push_notifications"
    proxy = "preloop.services.push_proxy"
    service = ApprovalService(AsyncMock(), "https://app.example.com")
    with (
        patch("asyncio.get_event_loop", return_value=loop),
        patch(f"{push}.get_apns_service", return_value=direct),
        patch(f"{push}.select_apns_service", return_value=direct),
        patch(f"{push}.is_fcm_configured", return_value=transport == "fcm"),
        patch(f"{push}.send_fcm_notification", fcm),
        patch(f"{proxy}.PUSH_PROXY_URL", "https://push.example.com"),
        patch(f"{proxy}.PUSH_PROXY_API_KEY", "fixture"),
        patch(f"{proxy}.httpx.AsyncClient", http),
        patch.object(service, "_still_awaiting_decision", AsyncMock(return_value=True)),
        patch.object(service, "_record_event", AsyncMock()),
    ):
        await service._send_push_notification(
            request,
            models.ApprovalWorkflow(approver_user_ids=[user_id]),
            escalated=method == "_send_escalation_notifications",
        )
    if transport == "apns":
        payload = apns.send_notification.await_args.kwargs["payload"]
        return {
            "body": payload["aps"]["alert"]["body"],
            "category": payload["aps"]["category"],
            "data": payload["data"],
        }
    if transport == "fcm":
        sent: dict[str, Any] = fcm.await_args.kwargs
        return sent
    posted: dict[str, Any] = client.post.await_args.kwargs["json"]
    return posted


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["apns", "ios proxy", "fcm", "android proxy"])
@pytest.mark.parametrize(
    "method", ["_send_push_notification", "_send_escalation_notifications"]
)
@pytest.mark.parametrize("whole", [True, False])
async def test_every_path_carries_the_note_and_the_field(
    method: str, transport: str, whole: bool
) -> None:
    request = models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        tool_name="pay",
        # A message is left out of a preview, but this summary holds all of it.
        tool_args={"amount": 25, "message": "hello"},
        summary="Allow pay with amount=25, message=hello?"
        if whole
        else "Pay 25 EUR to Example Ltd",
        status="pending",
        requested_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    sent = await _sent(method, transport, request)
    assert sent["data"]["shows_whole_call"] is whole
    assert sent["data"]["requires_open"] is False
    assert sent["body"].startswith(f"{SUMMARY_NOTE}\n") is not whole
    assert sent["data"]["body"] == sent["body"]
    if transport in ("apns", "ios proxy"):
        assert sent["category"] == "APPROVAL_REQUEST"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_args", "rule_context"),
    [
        ({"to": "[masked]"}, {"tool_args_redacted": True}),
        ({"to": "[masked]"}, {"reference_only": True}),
        ({"to": "x"}, {"has_held_content": True}),
        ({"to": "x", "_preloop_sealed_args": "sealed"}, None),
        ({"to": "x", "_preloop_policy_held_args": True}, None),
    ],
)
@pytest.mark.parametrize(
    "method", ["_send_push_notification", "_send_escalation_notifications"]
)
async def test_every_path_knows_a_call_the_server_kept_back(
    method: str, tool_args: dict[str, Any], rule_context: dict[str, Any] | None
) -> None:
    request = models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        tool_name="pay",
        tool_args=tool_args,
        summary=f"Allow pay with to={tool_args['to']}?",
        rule_context=rule_context,
        status="pending",
    )
    sent = await _sent(method, "apns", request)
    assert sent["category"] == "REVIEW_APPROVAL"
    assert sent["data"]["shows_whole_call"] is False
    assert sent["body"].startswith(SUMMARY_NOTE)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["fcm", "android proxy"])
@pytest.mark.parametrize(
    "method", ["_send_push_notification", "_send_escalation_notifications"]
)
@pytest.mark.parametrize("rule_context", [None, {"tool_args_redacted": True}])
async def test_android_never_draws_an_approval_itself(
    method: str, transport: str, rule_context: dict[str, Any] | None
) -> None:
    """With a notification block, Android draws the alert without its buttons."""
    request = models.ApprovalRequest(
        id=uuid4(),
        account_id=uuid4(),
        tool_name="pay",
        tool_args={"amount": 25},
        summary="Pay 25 EUR to Example Ltd",
        rule_context=rule_context,
        status="pending",
    )
    sent = await _sent(method, transport, request)
    if transport == "android proxy":
        assert sent["data_only"] is True
        assert sent["priority"] == "high"
    # A proxy that sends with this code reads the same data.
    with patch("firebase_admin.messaging.send", return_value="projects/x/1") as send:
        result = _send_fcm_sync(
            ANDROID_TOKEN, sent["title"], sent["body"], sent["data"], sent["priority"]
        )
    assert result["success"] is True
    message = send.call_args.args[0]
    assert message.notification is None
    assert message.android.notification is None
    assert message.android.priority == "high"
    # What every released app draws the alert from.
    assert message.data["title"] and message.data["body"]
    assert message.data["approval_request_id"] == str(request.id)
