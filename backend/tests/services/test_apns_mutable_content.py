"""Every iOS alert may be changed by the app before the phone draws it."""

from __future__ import annotations

import copy
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.models import models
from preloop.services.policy_notice_delivery import (
    build_push_payload,
    send_push_to_owners,
)
from preloop.services.push_notifications.apns_service import APNsService
from preloop.services.push_notifications.notification_payloads import (
    NotificationPayloadBuilder,
)
from preloop.services.push_notifications.test_send import build_test_payload

REQUEST = str(uuid.uuid4())


def _request(**kwargs: Any) -> dict[str, Any]:
    return NotificationPayloadBuilder.new_approval_request(
        request_id=REQUEST, account_id=str(uuid.uuid4()), **kwargs
    )


ALERTS = {
    "approval": lambda: _request(tool_name="Bash", tool_args={"command": "ls"}),
    "escalated": lambda: _request(tool_name="Bash", escalated=True),
    "question": lambda: _request(
        tool_name="ask_user", tool_args={"question": "Ship?", "options": ["a", "b"]}
    ),
    "external": lambda: _request(tool_name="pay", external_url="https://example.com"),
    "test": lambda: build_test_payload("approval", REQUEST),
    "policy_notice": lambda: build_push_payload(
        models.PolicyNoticeHit(
            id=uuid.uuid4(), account_id=uuid.uuid4(), rule_id="r", excerpt="text"
        )
    ),
    # What the hosted push proxy hands over for a self-hosted server.
    "proxied": lambda: {
        "aps": {"alert": {"title": "t", "body": "b"}, "category": "APPROVAL_REQUEST"},
        "account_id": "a",
        "data": {"account_id": "a"},
    },
    "plain_text": lambda: {"aps": {"alert": "Text"}},
}
QUIET = {
    "background": {"aps": {"content-available": 1}, "data": {"type": "sync"}},
    "badge": {"aps": {"badge": 0}},
    "no_aps": {"data": {"type": "sync"}},
}


async def _sent(payload: dict[str, Any]) -> dict[str, Any]:
    """Send a payload and return the JSON that APNs would get."""
    service = APNsService("TEAM", "KEY", "com.example.app", auth_key="unused")
    client = AsyncMock()
    client.post.return_value = MagicMock(status_code=200, headers={})
    with (
        patch.object(service, "_generate_jwt_token", return_value="token"),
        patch(
            "preloop.services.push_notifications.apns_service.httpx.AsyncClient"
        ) as factory,
    ):
        factory.return_value.__aenter__.return_value = client
        ok, _, _ = await service.send_notification("device", payload)
    assert ok
    sent: dict[str, Any] = client.post.call_args.kwargs["json"]
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ALERTS)
async def test_an_alert_says_so(kind: str) -> None:
    payload = ALERTS[kind]()
    before = copy.deepcopy(payload)
    sent = await _sent(payload)
    assert sent["aps"].pop("mutable-content") == 1
    assert "mutable-content" not in payload["aps"]
    assert sent == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", QUIET)
async def test_a_push_without_an_alert_is_unchanged(kind: str) -> None:
    assert await _sent(QUIET[kind]) == QUIET[kind]


def test_a_worker_alert_says_so() -> None:
    """Worker alerts come through the generic sender."""
    service = APNsService("TEAM", "KEY", "com.example.app", auth_key="unused")
    client = AsyncMock()
    client.post.return_value = MagicMock(status_code=200, headers={})
    prefs = MagicMock(enable_mobile_push=True, notify_worker_questions=True)
    prefs.get_device_entries.side_effect = lambda platform: (
        [("device", None)] if platform == "ios" else []
    )
    module = "preloop.services.push_notifications"
    with (
        patch.object(service, "_generate_jwt_token", return_value="token"),
        patch(f"{module}.apns_service.httpx.AsyncClient") as factory,
        patch(f"{module}.get_apns_service", return_value=service),
        patch(f"{module}.select_apns_service", return_value=service),
        patch(f"{module}.is_fcm_configured", return_value=False),
        patch(
            "preloop.services.policy_notice_delivery.notification_preferences"
            ".get_by_user",
            return_value=prefs,
        ),
    ):
        factory.return_value.__aenter__.return_value = client
        sent = send_push_to_owners(
            MagicMock(),
            [MagicMock(id=uuid.uuid4())],
            title="Worker question",
            body="Which branch?",
            data={"type": "session_attention", "account_id": "a"},
            category="SESSION_ATTENTION",
            preference="notify_worker_questions",
        )
    assert sent == 1
    aps = client.post.call_args.kwargs["json"]["aps"]
    assert aps["mutable-content"] == 1
    assert aps["alert"]["body"] == "Which branch?"
