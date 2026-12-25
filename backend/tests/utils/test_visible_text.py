"""Characters that hide or turn text are written out in every push."""

from __future__ import annotations

import runpy
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.services.push_notifications.notification_payloads import (
    PUSH_PAYLOAD_BUDGET_BYTES,
    NotificationPayloadBuilder,
    payload_size,
)
from preloop.utils.visible_text import visible_push_payload, visible_text

RLO = "\u202e"
ROOT = Path(__file__).resolve().parents[3]


def test_console_list_is_the_generated_one() -> None:
    """The console's copy is written from the Python list, never by hand."""
    script = runpy.run_path(str(ROOT / "scripts/generate_hidden_characters.py"))
    assert (ROOT / "frontend/src/generated/hidden-characters.ts").read_text(
        encoding="utf-8"
    ) == script["render_console"]()


@pytest.mark.parametrize(
    "code",
    [
        *(0x00, 0x08, 0x0B, 0x0D, 0x1B, 0x1F, 0x7F, 0x9F, 0xAD, 0x34F, 0x61C),
        *(0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180E, 0x180F, 0x200B, 0x200E),
        *(0x200F, 0x2028, 0x2029, 0x202A, 0x202E, 0x2060, 0x2066, 0x2069, 0x206A),
        *(0x206F, 0x2800, 0x3164, 0xFEFF, 0xFFA0, 0xFFF0, 0xFFFB, 0xD800, 0xDFFF),
        *(0x1BCA0, 0x1BCA3, 0x1D173, 0x1D17A, 0xE0000, 0xE0041, 0xE0FFF),
        # Joiners and variation selectors with nothing to shape.
        *(0x200C, 0x200D, 0xFE00, 0xFE0F),
    ],
)
def test_hidden_character_is_written_out(code: int) -> None:
    assert visible_text(f"a{chr(code)}b") == f"a\\u{{{code:X}}}b"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "rm -rf /tmp/x\n\tdone",
        "caf\u00e9 \u4f60\u597d",
        # A Persian word and a Hindi conjunct that need their joiner.
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
        "\u0915\u094d\u200d\u0937",
        # Emoji: presentation selector, family, heart on fire, skin tone.
        "\u26a0\ufe0f",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "\u2764\ufe0f\u200d\U0001f525",
        "\U0001f469\U0001f3fd\u200d\U0001f4bb",
        # Spaces that are visible as spaces.
        "10\u00a0000\u202f\u20ac",
    ],
)
def test_ordinary_text_is_unchanged(text: str) -> None:
    assert visible_text(text) == text


def test_twice_is_the_same_as_once() -> None:
    once = visible_text(f"a{RLO}b\u200d")
    assert visible_text(once) == once


def test_windows_line_ends_are_line_ends() -> None:
    assert visible_text("a\r\nb\u200b") == "a\nb\\u{200B}"


def test_only_alert_text_changes_in_a_payload() -> None:
    """The apps send options back, so those stay raw."""
    payload = {
        "aps": {"alert": {"title": RLO, "subtitle": RLO, "body": RLO}, "badge": 1},
        "body": RLO,
        "data": {"title": RLO, "question_options": [RLO]},
    }
    shown = "\\u{202E}"
    assert visible_push_payload(payload) == {
        "aps": {
            "alert": {"title": shown, "subtitle": shown, "body": shown},
            "badge": 1,
        },
        "body": shown,
        "data": {"title": shown, "question_options": [RLO]},
    }
    assert payload["body"] == RLO


def test_approval_push_is_written_out_and_still_fits() -> None:
    payload = NotificationPayloadBuilder.new_approval_request(
        request_id="request-1",
        tool_name="Bash",
        summary=RLO * 390,
        agent_name=f"Build{RLO}er",
        include_caller_in_title=True,
        tool_args={"command": "ls"},
    )
    alert = payload["aps"]["alert"]
    for text in (*alert.values(), payload["data"]["title"], payload["data"]["body"]):
        assert RLO not in text
    assert "\\u{202E}" in alert["body"]
    assert "\\u{202E}" in alert["title"]
    assert payload_size(payload) <= PUSH_PAYLOAD_BUDGET_BYTES


def _http(target: str) -> tuple[Any, AsyncMock]:
    client = AsyncMock()
    client.post.return_value = MagicMock(
        status_code=200, headers={}, json=MagicMock(return_value={"success": True})
    )
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=client)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return patch(target, factory), client


@pytest.mark.asyncio
async def test_apns_writes_out_any_payload() -> None:
    from preloop.services.push_notifications import apns_service

    service = apns_service.APNsService("team", "key", "app", auth_key="synthetic")
    patched, client = _http(
        "preloop.services.push_notifications.apns_service.httpx.AsyncClient"
    )
    with patched, patch.object(service, "_generate_jwt_token", return_value="jwt"):
        await service.send_notification(
            "device", {"aps": {"alert": {"title": "Worker failed", "body": RLO}}}
        )
    sent = client.post.await_args.kwargs["json"]
    assert sent["aps"]["alert"] == {"title": "Worker failed", "body": "\\u{202E}"}


@pytest.mark.asyncio
async def test_fcm_writes_out_any_payload() -> None:
    from preloop.services.push_notifications import fcm_service

    with (
        patch.object(fcm_service, "_initialize_fcm", return_value=True),
        patch.object(fcm_service, "_send_fcm_sync", return_value={}) as send,
    ):
        await fcm_service.send_fcm_notification(
            "device", RLO, RLO, {"body": RLO, "id": "1"}, subtitle=RLO
        )
    shown = "\\u{202E}"
    assert send.call_args.args == (
        "device",
        shown,
        shown,
        {"body": shown, "id": "1"},
        "high",
        shown,
    )


@pytest.mark.asyncio
async def test_proxy_writes_out_any_payload() -> None:
    from preloop.services import push_proxy

    patched, client = _http("preloop.services.push_proxy.httpx.AsyncClient")
    with (
        patched,
        patch.object(push_proxy, "PUSH_PROXY_URL", "https://push.example.com"),
        patch.object(push_proxy, "PUSH_PROXY_API_KEY", "synthetic"),
    ):
        await push_proxy.send_push_via_proxy(
            platform="android",
            device_token="device",
            title=RLO,
            body=RLO,
            subtitle=RLO,
            data={"title": RLO},
        )
    sent = client.post.await_args.kwargs["json"]
    shown = "\\u{202E}"
    assert (sent["title"], sent["body"], sent["subtitle"]) == (shown,) * 3
    assert sent["data"] == {"title": shown}
