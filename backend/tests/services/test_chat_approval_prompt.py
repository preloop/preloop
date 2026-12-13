"""Render private approval prompts without connecting to a chat provider."""

import json
from uuid import UUID

import pytest

from preloop.models import models
from preloop.services.chat_worker import _approval_prompt
from preloop.services.slack_approvals import settings
from preloop.utils.encryption import encrypt_value


@pytest.mark.parametrize("verification_secret", ["", "fixture-secret"])
def test_mattermost_approval_links(
    verification_secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the deadline and signed-in review actions with the fallback title."""
    monkeypatch.setattr(settings, "preloop_url", "https://example.com")
    request_id = UUID("00000000-0000-4000-8000-000000000001")
    connection = models.ChatConnection(
        provider="mattermost",
        workspace_id="fixture-workspace",
        credentials_encrypted=encrypt_value(
            json.dumps(
                {
                    "verification_secret": verification_secret,
                    "bot_token": "fixture-token",
                }
            )
        ),
    )
    link = f"https://example.com/console/approval/{request_id}"

    message = _approval_prompt(
        connection, request_id, {"timeout_approval_notice": "Approves in 10 minutes."}
    )

    assert message == (
        "**Preloop approval needs your review.**\n"
        "Approves in 10 minutes.\n"
        f"[Approve]({link}?action=approve) · [Decline]({link}?action=decline) · "
        f"[Open in Preloop]({link})"
    )
