"""Approval channel rendering and recipient boundaries for a policy hold."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.api.endpoints.public_approval import _to_public_request
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_approval_request,
    crud_chat,
    crud_user,
    notification_preferences,
)
from preloop.models.db import session
from preloop.services import approval_review, approval_service, slack_approvals
from preloop.services import push_notifications, push_proxy
from preloop.services.push_notifications.notification_payloads import (
    PUSH_PAYLOAD_BUDGET_BYTES,
    NotificationPayloadBuilder,
    payload_size,
)
from preloop.services.sensitive_data import reference
from preloop.utils import email

HELD = "example-sensitive-value <@everyone>"
REASON = "The model content policy requires approval to send this prompt."
ORIGINAL = {
    "segments": [
        {
            "role": "user",
            "text": "a" * 800 + HELD + "b" * 800,
            "spans": [[800, 800 + len(HELD)]],
        }
    ]
}


@pytest.fixture
def request_row(monkeypatch: pytest.MonkeyPatch) -> models.ApprovalRequest:
    """Supply synthetic policy metadata and a mocked decrypt operation."""
    monkeypatch.setattr(reference, "unseal_original", Mock(return_value=ORIGINAL))
    return models.ApprovalRequest(
        id=UUID(int=11),
        account_id=UUID(int=12),
        approval_workflow=models.ApprovalWorkflow(approvals_required=1),
        status="pending",
        requested_at=datetime.now(UTC).replace(tzinfo=None),
        expires_at=(datetime.now(UTC) + timedelta(minutes=5)).replace(tzinfo=None),
        tool_name="model.request",
        tool_args={
            "target": "model.request",
            "model": "example-model",
            reference.SEALED_ARGS_KEY: "example-sealed-value",
        },
        managed_agent_name="Example agent",
        rule_context={
            "source": "model_io_rule",
            "rule_name": "Review sensitive text",
            "explanation": REASON,
            "detector_summary": {"pii.found": True},
        },
    )


@pytest.mark.parametrize("view,status", [("redacted", "pending"), (None, "approved")])
def test_original_is_unavailable_for_redacted_or_resolved(
    request_row: models.ApprovalRequest, view: str | None, status: str
) -> None:
    """Avoid decrypting for policies or states without original access."""
    request_row.rule_context["approver_view"] = view
    request_row.status = status
    assert approval_review.pending_original(request_row) is None
    reference.unseal_original.assert_not_called()


def test_public_view_has_question_and_metadata_only(
    request_row: models.ApprovalRequest,
) -> None:
    """Keep arguments, the seal, and detector internals off the token view."""
    public = _to_public_request(request_row, [])
    assert public.summary == (
        "Example agent wants to send a prompt to example-model with content "
        "flagged by the sensitive data policy. Allow it?"
    )
    assert public.rule_context["rule_name"] == "Review sensitive text"
    assert public.rule_context["explanation"] == REASON
    assert public.tool_args == {}
    assert public.agent_reasoning is None
    reference.unseal_original.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [True, False])
async def test_slack_only_edits_private_dms_with_held_content(
    monkeypatch: pytest.MonkeyPatch,
    request_row: models.ApprovalRequest,
    direct: bool,
) -> None:
    """Render a literal highlighted span and persist only metadata in the queue."""
    actor = models.User(id=uuid4(), account_id=request_row.account_id, is_active=True)
    db = Mock(spec=Session)
    row = models.ChatWork(
        id=uuid4(),
        user_id=actor.id if direct else None,
        external_user_id="UEXAMPLE",
        payload={
            "slack_approval": str(request_row.id),
            "chat_recipient_context": "Also asked: Review team",
            **(
                {"actor_id": str(actor.id), "personal_approval": True}
                if direct
                else {"channel_id": "CEXAMPLE"}
            ),
        },
    )
    connection = models.ChatConnection(account_id=request_row.account_id)
    monkeypatch.setattr(
        crud_account, "get", Mock(return_value=models.Account(is_active=True))
    )
    monkeypatch.setattr(crud_approval_request, "get", Mock(return_value=request_row))
    monkeypatch.setattr(crud_chat, "principal", Mock(return_value=actor))
    monkeypatch.setattr(crud_chat, "eligible_approver", Mock(return_value=True))
    monkeypatch.setattr(crud_chat, "transition", Mock())
    monkeypatch.setattr(slack_approvals, "has_permission", Mock(return_value=True))
    broker = Mock()
    broker.request = AsyncMock()
    monkeypatch.setattr(slack_approvals, "ChatBroker", Mock(return_value=broker))
    monkeypatch.setattr(slack_approvals, "end_read_transaction", Mock())
    monkeypatch.setattr(approval_service, "audit_chat_approval_delivery", AsyncMock())
    send = AsyncMock(
        side_effect=[{"channel": {"id": "DEXAMPLE"}}, {"ts": "1.1"}]
        if direct
        else [{"ts": "1.1"}]
    )
    monkeypatch.setattr(slack_approvals, "slack_post", send)

    await slack_approvals.deliver_approval(db, connection, Mock(), row, Mock())

    message = send.await_args.kwargs
    blocks = message["blocks"]
    assert "Allow it?" in blocks[0]["text"]["text"]
    assert blocks[0]["text"]["text"].startswith("Example agent wants to")
    assert str(blocks).count("Example agent") == 1
    assert any(
        block.get("type") == "context"
        and {"type": "plain_text", "text": "Rule: Review sensitive text"}
        in block["elements"]
        for block in blocks
    )
    assert any(
        block.get("fields")
        == [slack_approvals.plain("Reason"), slack_approvals.plain(REASON)]
        for block in blocks
    )
    assert ("Also asked: Review team" in str(message)) is direct
    assert HELD not in message["text"]
    assert (HELD in json.dumps(blocks)) is direct
    if direct:
        assert blocks[1]["elements"][0]["elements"][1] == {
            "type": "text",
            "text": HELD,
            "style": {"bold": True},
        }
    assert HELD not in str(crud_chat.transition.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "escalated"), [(True, False), (False, False), (True, True)]
)
async def test_email_opt_in(
    monkeypatch: pytest.MonkeyPatch,
    request_row: models.ApprovalRequest,
    enabled: bool,
    escalated: bool,
) -> None:
    """Default to a sign-in link and escape highlighted opt-in excerpts."""
    actor = models.User(
        id=uuid4(),
        account_id=request_row.account_id,
        is_active=True,
        email="approver@example.com",
    )
    db = AsyncMock()
    db.run_sync.side_effect = lambda method, *args: method(Mock(spec=Session), *args)
    monkeypatch.setattr(session, "get_db_session", lambda: iter([Mock(spec=Session)]))
    monkeypatch.setattr(
        notification_preferences, "get_by_user", Mock(return_value=None)
    )
    monkeypatch.setattr(crud_user, "get", Mock(return_value=actor))
    monkeypatch.setattr(
        crud_account,
        "get",
        Mock(
            return_value=models.Account(
                meta_data={approval_review.EMAIL_CONTENT_SETTING: enabled},
            )
        ),
    )
    monkeypatch.setattr(crud_approval_request, "get", Mock(return_value=request_row))
    monkeypatch.setattr(crud_chat, "eligible_approver", Mock(return_value=True))
    send = Mock()
    monkeypatch.setattr(email, "send_email", send)
    service = approval_service.ApprovalService(db, "https://app.example.com")

    result = await service._send_email_notification(
        request_row,
        request_row.approval_workflow,
        [actor.id],
        escalated=escalated,
    )

    assert result["sent"] == 1
    _, subject, plain, html = send.call_args.args
    assert subject.startswith("ESCALATED: ") is escalated
    assert subject.count("Example agent") == 1
    assert "Example agent wants to" in subject
    assert (
        f"respond by {request_row.expires_at:%Y-%m-%d %H:%M UTC}" in plain
    ) is escalated
    assert REASON in plain
    assert "Sign in to Preloop" in plain
    assert f"/console/approval/{request_row.id}" in plain
    assert "?token=" not in plain
    assert (HELD in plain) is enabled
    assert ("<mark>example-sensitive-value &lt;@everyone&gt;</mark>" in html) is enabled


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "escalated"), [("ios", False), ("android", False), ("ios", True)]
)
async def test_push_excerpts_only_reach_decision_capable_devices(
    monkeypatch: pytest.MonkeyPatch,
    request_row: models.ApprovalRequest,
    platform: str,
    escalated: bool,
) -> None:
    """Use the same bounded body over both transports for a paired device."""
    actor = models.User(
        id=uuid4(),
        username="example",
        account_id=request_row.account_id,
        is_active=True,
    )
    db = AsyncMock()
    paired, unpaired = "paired-device", "unpaired-device"
    prefs = Mock(enable_mobile_push=True)
    prefs.get_device_entries.return_value = (
        [(paired, None), (unpaired, None)] if platform == "ios" else []
    )
    prefs.get_device_tokens.return_value = (
        [paired, unpaired] if platform == "android" else []
    )
    monkeypatch.setattr(session, "get_db_session", lambda: iter([Mock(spec=Session)]))
    monkeypatch.setattr(
        notification_preferences, "get_by_user", Mock(return_value=prefs)
    )
    monkeypatch.setattr(crud_approval_request, "get", Mock(return_value=request_row))
    monkeypatch.setattr(crud_user, "get_by_ids", Mock(return_value=[actor]))
    monkeypatch.setattr(crud_chat, "eligible_approver", Mock(return_value=True))
    monkeypatch.setattr(
        crud_api_key,
        "get_by_user",
        Mock(
            return_value=[
                models.ApiKey(
                    id=uuid4(),
                    user_id=actor.id,
                    account_id=actor.account_id,
                    is_active=True,
                    scopes=["decide_approvals", {"device_token": paired}],
                ),
            ]
        ),
    )
    monkeypatch.setattr(
        approval_service, "_operator_present_at_machine", Mock(return_value=False)
    )
    monkeypatch.setattr(push_notifications, "get_apns_service", Mock(return_value=None))
    monkeypatch.setattr(
        push_notifications, "is_fcm_configured", Mock(return_value=False)
    )
    monkeypatch.setattr(push_proxy, "is_push_proxy_configured", Mock(return_value=True))
    send = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(push_proxy, "send_push_via_proxy", send)
    service = approval_service.ApprovalService(db, "https://app.example.com")

    result = await service._send_push_notification(
        request_row,
        request_row.approval_workflow,
        user_ids=[actor.id],
        escalated=escalated,
    )

    assert result["sent"] == 2
    delivered = {
        call.kwargs["device_token"]: call.kwargs for call in send.await_args_list
    }
    assert f"〔{HELD}〕" in delivered[paired]["body"]
    assert HELD not in delivered[unpaired]["body"]
    for message in delivered.values():
        assert message["platform"] == platform
        assert "Review sensitive text" in message["body"]
        assert REASON in message["body"]
        assert message["priority"] == ("high" if escalated else "normal")
        title = "Escalated Approval" if escalated else "New Approval Request"
        assert message["title"] == f"{title} · Example agent"
        assert message["data"]["request_path"] == f"/console/approval/{request_row.id}"


def test_push_body_stays_within_provider_budget() -> None:
    """Keep a UTF-8 excerpt and the request path in the bounded alert."""
    review = approval_review.Review("Allow it?", "Example rule", "Example reason")
    excerpt = approval_review.Excerpt("", "🧪" * 146, "")
    payload = NotificationPayloadBuilder.new_approval_request(
        "example-id",
        "model.request",
        policy_review=review,
        excerpt=excerpt,
    )
    assert payload_size(payload) <= PUSH_PAYLOAD_BUDGET_BYTES
    assert excerpt.plain() in payload["aps"]["alert"]["body"]
    assert payload["data"]["request_path"] == "/console/approval/example-id"


def test_classifier_only_tool_excerpt_uses_scanned_arguments() -> None:
    """Skip internal markers, empty values and booleans in a classifier-only hold."""
    request = models.ApprovalRequest(
        tool_name="example_tool",
        tool_args={},
        rule_context={
            "source": "sensitive_data_rule",
            "detector_summary": {"classifier.flagged": True},
        },
    )
    excerpt = approval_review.held_excerpt(
        request,
        {
            "_preloop_origin": {"session_id": "internal"},
            "enabled": True,
            "content": HELD,
        },
        150,
    )
    assert excerpt is not None
    assert excerpt.flagged == HELD


@pytest.mark.asyncio
async def test_policy_hold_escalation_delivers_escalated_notifications(
    monkeypatch: pytest.MonkeyPatch, request_row: models.ApprovalRequest
) -> None:
    """Route a policy hold to the escalation contacts with escalation context."""
    db = AsyncMock()
    db.run_sync.side_effect = lambda method: method(Mock(spec=Session))
    workflow = request_row.approval_workflow
    recipient = uuid4()
    workflow.escalation_user_ids = [recipient]
    service = approval_service.ApprovalService(db, "https://app.example.com")
    monkeypatch.setattr(service, "_record_event", AsyncMock())
    email = AsyncMock(return_value={"success": True})
    push = AsyncMock(return_value={"success": True, "sent": 1})
    monkeypatch.setattr(service, "_send_email_notification", email)
    monkeypatch.setattr(service, "_send_push_notification", push)

    result = await service._send_escalation_notifications(request_row, workflow)

    assert result["push_sent"] == 1
    email.assert_awaited_once_with(
        request_row, workflow, user_ids=[recipient], escalated=True
    )
    push.assert_awaited_once_with(
        request_row, workflow, user_ids=[recipient], escalated=True
    )


@pytest.mark.parametrize("recipient", ["shared", "restricted", "self", "permitted"])
def test_slack_composite_visibility(
    monkeypatch: pytest.MonkeyPatch, request_row: models.ApprovalRequest, recipient: str
) -> None:
    """The same visibility decision covers fallback text, blocks and review forms."""
    from preloop.services import approval_attribution, member_scope

    db = Mock(spec=Session)
    actor = models.User(id=uuid4(), account_id=request_row.account_id)
    request_row.managed_agent_name = "Example client, signed in as Example member"
    monkeypatch.setattr(
        request_row,
        "requester_user_id",
        actor.id if recipient == "self" else uuid4(),
        raising=False,
    )
    monkeypatch.setattr(request_row, "requester_name", "Example member", raising=False)
    monkeypatch.setattr(approval_attribution, "attach_attribution", Mock())
    monkeypatch.setattr(
        member_scope,
        "own_work_user_id",
        Mock(return_value=None if recipient == "permitted" else actor.id),
    )
    requester = slack_approvals.visible_requester(
        db, request_row, None if recipient == "shared" else actor
    )
    visible = recipient in {"self", "permitted"}
    for kind in ("hold", "runner", "question", "ordinary"):
        if kind != "hold":
            request_row.rule_context = (
                {"runner_flow": {"runner": {"name": "Runner"}}}
                if kind == "runner"
                else {}
            )
            request_row.tool_name = (
                "ask_user" if kind == "question" else "update_record"
            )
            request_row.tool_args = (
                {"question": "Continue?"} if kind == "question" else {}
            )
        message, _ = slack_approvals.approval_message(
            request_row, uuid4(), [], requester=requester
        )
        for part in (message["text"], str(message["blocks"])):
            assert "Example client" in part
            assert ("Example member" in part) is visible
        if kind == "ordinary":
            modal = slack_approvals.review_modal(
                request_row, "receipt", None, requester
            )
            assert ("Example member" in str(modal)) is visible
            assert message["text"].count("Example member") == 2 * int(visible)
    assert request_row.managed_agent_name.endswith("Example member")


@pytest.mark.parametrize(
    ("recorded", "current"),
    [
        ("Previous name", "Updated name"),
        ("Example member", "Example   member"),
        ("m" * 140, "m" * 160),
    ],
)
def test_private_requester_is_authorized_by_identity(
    request_row: models.ApprovalRequest, recorded: str, current: str
) -> None:
    """Profile edits and MCP display limits do not change who can see a label."""
    request_row.rule_context = {}
    request_row.tool_args = {}
    request_row.managed_agent_name = f"Example client, signed in as {recorded}"
    for requester in (current, None):
        message, _ = slack_approvals.approval_message(
            request_row, uuid4(), [], requester=requester
        )
        expected = request_row.managed_agent_name if requester else "Example client"
        assert message["text"].splitlines()[1] == f"Asked by {expected}"
        assert current not in str(message)
        if not requester:
            assert recorded not in str(message)


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [True, False])
@pytest.mark.parametrize(
    "caller", [None, "Example client", "🧪" * 2000], ids=["absent", "short", "long"]
)
async def test_question_transport_bodies(
    monkeypatch: pytest.MonkeyPatch,
    request_row: models.ApprovalRequest,
    proxy: bool,
    caller: str | None,
) -> None:
    """Serialize a single question to both devices without contacting providers."""
    import httpx
    from firebase_admin import messaging
    from preloop.services.push_notifications import fcm_service
    from preloop.services.push_notifications.apns_service import APNsService

    request_row.managed_agent_name = caller
    request_row.tool_name = "ask_user"
    request_row.tool_args = {"question": "Continue?", "options": ["Yes", "No"]}
    request_row.rule_context = {}
    prefs = Mock(enable_mobile_push=True)
    prefs.get_device_entries.return_value = [("ios-fixture", None)]
    prefs.get_device_tokens.return_value = ["synthetic:" + "a" * 110]
    monkeypatch.setattr(session, "get_db_session", lambda: iter([Mock(spec=Session)]))
    monkeypatch.setattr(
        notification_preferences, "get_by_user", Mock(return_value=prefs)
    )
    monkeypatch.setattr(
        approval_service, "_operator_present_at_machine", Mock(return_value=False)
    )
    apns = APNsService("fixture", "fixture", "com.example.app", auth_key="fixture")
    monkeypatch.setattr(apns, "_generate_jwt_token", Mock(return_value="fixture"))
    monkeypatch.setattr(
        push_notifications, "get_apns_service", lambda: None if proxy else apns
    )
    monkeypatch.setattr(push_notifications, "is_fcm_configured", lambda: not proxy)
    monkeypatch.setattr(fcm_service, "_initialize_fcm", lambda: True)
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_URL", "https://example.com/push")
    monkeypatch.setattr(push_proxy, "PUSH_PROXY_API_KEY", "fixture")
    bodies: list[bytes] = []

    async def capture_http(
        client: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(200, json={"success": True}, request=request)

    def capture_fcm(message: messaging.Message) -> str:
        bodies.append(str(message).encode())
        return "example"

    monkeypatch.setattr(httpx.AsyncClient, "send", capture_http)
    monkeypatch.setattr(messaging, "send", capture_fcm)
    service = approval_service.ApprovalService(AsyncMock(), "https://example.com")
    result = await service._send_push_notification(
        request_row, request_row.approval_workflow, user_ids=[uuid4()]
    )
    assert result["sent"] == len(bodies) == 2
    assert all(len(body) <= 4096 for body in bodies)
    ios, android = map(json.loads, bodies)
    title = android["data"]["title"]
    if caller:
        assert title.startswith("Agent question · " + caller[:10])
    else:
        assert title == "Agent question"
    assert android["data"]["request_kind"] == "question"
    if proxy:
        assert android["title"] == ios["title"] == ios["data"]["title"] == title
    else:
        assert "notification" not in android
        assert ios["aps"]["alert"]["title"] == ios["data"]["title"] == "Agent question"
        if caller:
            assert caller[:10] in ios["aps"]["alert"]["subtitle"]


def test_private_delivery_resolves_each_recipient(
    monkeypatch: pytest.MonkeyPatch, request_row: models.ApprovalRequest
) -> None:
    """Sharing a delivery batch must not share visibility between recipients."""
    from preloop.services import approval_attribution, member_scope

    db = Mock(spec=Session)
    owner, viewer, restricted = [
        models.User(id=uuid4(), account_id=request_row.account_id) for _ in range(3)
    ]
    label = "Example client, signed in as Example member"
    request_row.managed_agent_name = label
    monkeypatch.setattr(request_row, "requester_user_id", owner.id, raising=False)
    monkeypatch.setattr(request_row, "requester_name", "Updated name", raising=False)
    monkeypatch.setattr(crud_approval_request, "get", Mock(return_value=request_row))
    monkeypatch.setattr(
        crud_user, "get_by_ids", Mock(return_value=[owner, viewer, restricted])
    )
    monkeypatch.setattr(approval_attribution, "attach_attribution", Mock())
    monkeypatch.setattr(
        member_scope,
        "own_work_user_id",
        lambda db, actor: None if actor is viewer else actor.id,
    )
    assert approval_attribution.notification_callers(
        db, request_row, [owner.id, viewer.id, restricted.id]
    ) == {
        str(owner.id): label,
        str(viewer.id): label,
        str(restricted.id): "Example client",
    }
