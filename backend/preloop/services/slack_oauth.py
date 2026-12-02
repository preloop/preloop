"""Bounded Slack OAuth exchange and replica-owned refresh-token rotation."""

from __future__ import annotations
import asyncio
import json
import os
import time
from typing import Any

import httpx
from sqlalchemy.orm import Session
from preloop.models import models
from preloop.models.crud import crud_chat
from preloop.services.chat_providers import ChatProviderError
from preloop.utils.encryption import decrypt_value, encrypt_value


async def exchange_slack(fields: dict[str, str]) -> dict[str, Any]:
    """Secrets go only to Slack's fixed TLS endpoint, never through redirects."""
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(trust_env=False) as client:
            async with client.stream(
                "POST",
                "https://slack.com/api/oauth.v2.access",
                data={
                    **fields,
                    "client_id": os.environ["CHAT_SLACK_CLIENT_ID"],
                    "client_secret": os.environ["CHAT_SLACK_CLIENT_SECRET"],
                },
                timeout=10,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise ChatProviderError("Slack authorization failed")
                raw = bytearray()
                async for chunk in response.aiter_bytes(8192):
                    raw.extend(chunk)
                    if len(raw) > 65536:
                        raise ChatProviderError(
                            "Slack authorization response is too large"
                        )
                data = json.loads(bytes(raw))
                if (
                    not isinstance(data, dict)
                    or data.get("ok") is not True
                    or not isinstance(data.get("access_token"), str)
                ):
                    raise ChatProviderError("Slack authorization failed; start again")
                return data
    except (httpx.HTTPError, ValueError, TimeoutError, KeyError) as exc:
        raise ChatProviderError(
            "Slack authorization failed; check app configuration and start again"
        ) from exc


# auth.test errors that mean the token's installation is gone for good. An
# expired rotating token is not listed: its refresh token may still be valid.
SLACK_REVOKED_ERRORS = frozenset({"invalid_auth", "account_inactive", "token_revoked"})


async def slack_token_revoked(bot_token: str) -> bool:
    """Ask Slack whether a stored bot token still belongs to a live installation.

    Args:
        bot_token: The bot token a connection holds.

    Returns:
        True when Slack definitively refuses the token as revoked or
        uninstalled, False when Slack accepts it.

    Raises:
        ChatProviderError: Slack could not be reached or gave any other answer.
            Callers treat that as "still installed".
    """
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(
                "https://slack.com/api/auth.test",
                headers={"Authorization": f"Bearer {bot_token}"},
                timeout=10,
                follow_redirects=False,
            )
            if response.status_code != 200 or len(response.content) > 65536:
                raise ChatProviderError("Slack token check failed")
            data = response.json()
    except (httpx.HTTPError, ValueError, TimeoutError) as exc:
        raise ChatProviderError("Slack token check failed") from exc
    if not isinstance(data, dict):
        raise ChatProviderError("Slack token check failed")
    if data.get("ok") is True:
        return False
    if data.get("error") in SLACK_REVOKED_ERRORS:
        return True
    raise ChatProviderError("Slack token check failed")


async def refresh_slack_connection(
    db: Session, connection: models.ChatConnection, listener_token: str
) -> bool:
    """Only the connection's leased worker rotates its encrypted refresh token."""
    old_ciphertext = connection.credentials_encrypted
    state = json.loads(decrypt_value(old_ciphertext))
    if (
        not state.get("slack_refresh_token")
        or float(state.get("slack_token_expires_at", 0)) > time.time() + 300
    ):
        return True
    connection_id = connection.id
    # Release the read transaction before the token endpoint call.
    db.commit()
    try:
        data = await exchange_slack(
            {
                "grant_type": "refresh_token",
                "refresh_token": state["slack_refresh_token"],
            }
        )
        if not data.get("refresh_token") or not isinstance(data.get("expires_in"), int):
            raise ChatProviderError("Slack did not return rotated credentials")
        state.update(
            bot_token=data["access_token"],
            slack_refresh_token=data["refresh_token"],
            slack_token_expires_at=time.time() + data["expires_in"],
        )
        return crud_chat.rotate_credentials(
            db,
            connection_id,
            listener_token,
            old_ciphertext,
            encrypt_value(json.dumps(state)),
        )
    except ChatProviderError:
        crud_chat.listener_health(
            db,
            connection_id,
            listener_token,
            "reconnecting",
            last_error="Slack token refresh failed; reinstall if authorization was revoked",
        )
        return False
