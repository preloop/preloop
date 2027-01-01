"""Authenticate chat ingress and deliver private replies through provider APIs."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
import ssl
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import parse_qs, urlparse, quote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

LINKED_APPROVER_AUTH_ERROR = (
    "Preloop could not authenticate the linked approver. "
    "Check the linked account and its sign-in policy."
)
MAX_EVENT_BYTES = 65_536
# A Slack interaction echoes the blocks, including the complete review view.
# Allow for JSON escaping, form encoding and the signed envelope.
MAX_CARD_BYTES = 512 * 1024
MAX_MESSAGE_CHARS = 8_000
DISCORD_MESSAGE_CHARS = 2_000


class ChatProviderError(ValueError):
    """The request is invalid or the provider refused delivery."""


class ChatProviderRetryError(ChatProviderError):
    """A definite non-delivery that can be retried by the durable worker."""

    def __init__(self, retry_after: float) -> None:
        super().__init__("Provider delivery rate limited")
        self.retry_after = retry_after


class TeamsInstallRequiredError(ChatProviderError):
    """Personal installation is required before delivery."""


TEAMS_INSTALL_ERROR = (
    "Teams refused delivery; the user must open the Preloop app in Teams"
)


@dataclass(frozen=True)
class ChatProviderConfig:
    """Server-owned provider credentials, never returned to the model."""

    provider: str
    workspace_id: str
    verification_secret: str
    bot_token: str
    bot_user_id: str = ""
    base_url: str = ""
    teams_app_tenant_id: str = ""
    slack_refresh_token: str = ""
    slack_token_expires_at: float = 0.0
    slack_installed_at: float = 0.0


@dataclass(frozen=True)
class ChatInbound:
    """An authenticated external identity and bounded message."""

    event_id: str
    user_id: str
    channel_id: str
    text: str
    is_private: bool
    thread_id: str = ""
    service_url: str = ""
    provider_conversation_id: str = ""


@dataclass(frozen=True)
class ChatIngress:
    """Immediate provider acknowledgement and optional durable work."""

    acknowledgement: dict[str, Any]
    event: ChatInbound | None = None
    interaction: dict[str, Any] | None = None
    slack_app_id: str | None = None


def slack_app_identifier(value: Any) -> str | None:
    """Return a Slack app ID if the provider included one."""
    if isinstance(value, str) and re.fullmatch(r"A[A-Z0-9]{2,31}", value):
        return value
    return None


def _timestamp(value: str, now: float) -> None:
    try:
        timestamp = int(value)
    except (ValueError, TypeError) as exc:
        raise ChatProviderError("Invalid request timestamp") from exc
    if abs(now - timestamp) > 300:
        raise ChatProviderError("Expired request timestamp")


def _object(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ChatProviderError("Invalid event body") from exc
    if not isinstance(value, dict):
        raise ChatProviderError("Expected an event object")
    return value


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ChatProviderError(f"Invalid {label}")
    return value


def _string(value: Any, label: str, limit: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ChatProviderError(f"Invalid {label}")
    return value


def ingress_limit(provider: str, content_type: str) -> int:
    """Reserve room for Slack's form envelope only on Slack connections."""
    if (
        provider == "slack"
        and content_type.split(";")[0] == "application/x-www-form-urlencoded"
    ):
        return MAX_CARD_BYTES
    return MAX_EVENT_BYTES


def verify_slack_signature(
    secret: str, raw: bytes, headers: Mapping[str, str], now: float
) -> None:
    """Authenticate the raw Slack body before decoding its workspace or payload."""
    if not secret:
        raise ChatProviderError("Slack signing secret unavailable")
    timestamp = headers.get("x-slack-request-timestamp", "")
    _timestamp(timestamp, now)
    digest = hmac.new(
        secret.encode(),
        b"v0:" + timestamp.encode() + b":" + raw,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest("v0=" + digest, headers.get("x-slack-signature", "")):
        raise ChatProviderError("Invalid provider signature")


def verify_ingress(
    config: ChatProviderConfig,
    raw: bytes,
    headers: Mapping[str, str],
    *,
    now: float | None = None,
    signing_keys: list[dict[str, Any]] | None = None,
) -> ChatIngress:
    """Verify a provider signature before trusting any identity or message."""
    headers = {k.lower(): v for k, v in headers.items()}
    # Direct-message Mattermost connections have no slash-command secret. Their
    # button presses are authenticated by the signed context below.
    if (
        config.provider not in {"teams", "mattermost"}
        and not config.verification_secret
    ) or len(raw) > ingress_limit(config.provider, headers.get("content-type", "")):
        raise ChatProviderError("Invalid request")
    now = time.time() if now is None else now
    if config.provider == "teams":
        from preloop.services.teams_auth import (
            service_url_allowed,
            verify_activity_token,
        )

        body = _object(raw)
        service_url = _string(body.get("serviceUrl"), "Teams service URL", 2048)
        authorization = headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer":
            raise ChatProviderError("Invalid Teams token")
        verify_activity_token(
            token, signing_keys or [], config.bot_user_id, service_url, now=now
        )
        conversation = _mapping(body.get("conversation"), "Teams conversation")
        tenant = _mapping(
            _mapping(body.get("channelData"), "Teams channel").get("tenant"),
            "Teams tenant",
        )
        recipient = _mapping(body.get("recipient"), "Teams recipient")
        sender = _mapping(body.get("from"), "Teams sender")
        bot_id = "28:" + config.bot_user_id
        if (
            body.get("channelId") != "msteams"
            or not service_url_allowed(service_url)
            or not config.workspace_id
            or config.workspace_id != config.teams_app_tenant_id
            or conversation.get("tenantId") != config.workspace_id
            or tenant.get("id") != config.workspace_id
            or recipient.get("id") != bot_id
        ):
            raise ChatProviderError("Invalid Teams activity")
        if (
            body.get("type") != "message"
            or conversation.get("conversationType") != "personal"
            or sender.get("id") == bot_id
            or sender.get("role") == "bot"
            or str(sender.get("id", "")).startswith("28:")
        ):
            return ChatIngress({})
        conversation_id = _string(conversation.get("id"), "Teams conversation ID", 2048)
        activity_id = _string(body.get("id"), "Teams activity ID")
        text = _string(body.get("text"), "message", MAX_MESSAGE_CHARS)
        entities = body.get("entities", [])
        if not isinstance(entities, list):
            raise ChatProviderError("Invalid Teams entities")
        for entity in entities:
            if (
                isinstance(entity, dict)
                and entity.get("type") == "mention"
                and isinstance(entity.get("mentioned"), dict)
                and entity["mentioned"].get("id") == bot_id
                and isinstance(entity.get("text"), str)
            ):
                text = text.replace(entity["text"], "").strip()
        if not text:
            return ChatIngress({})
        return ChatIngress(
            {},
            ChatInbound(
                event_id=hashlib.sha256(
                    (conversation_id + ":" + activity_id).encode()
                ).hexdigest(),
                user_id=_string(sender.get("aadObjectId"), "Teams user ID"),
                channel_id=hashlib.sha256(conversation_id.encode()).hexdigest(),
                text=text,
                is_private=True,
                service_url=service_url,
                provider_conversation_id=conversation_id,
            ),
        )
    if config.provider == "slack":
        verify_slack_signature(config.verification_secret, raw, headers, now)
        if (
            headers.get("content-type", "").split(";")[0]
            == "application/x-www-form-urlencoded"
        ):
            fields = parse_qs(raw.decode(), strict_parsing=True, max_num_fields=1)
            values = fields.get("payload", [])
            if len(values) != 1:
                raise ChatProviderError("Missing interaction")
            payload = _object(values[0].encode())
            if _mapping(payload.get("team"), "team").get("id") != config.workspace_id:
                raise ChatProviderError("Workspace does not match connection")
            if payload.get("type") not in {"block_actions", "view_submission"}:
                raise ChatProviderError("Unsupported Slack interaction")
            return ChatIngress(
                {},
                interaction=payload,
                slack_app_id=slack_app_identifier(payload.get("api_app_id")),
            )
        body = _object(raw)
        if body.get("type") == "url_verification":
            return ChatIngress(
                {"challenge": _string(body.get("challenge"), "challenge")}
            )
        if body.get("team_id") != config.workspace_id:
            raise ChatProviderError("Workspace does not match connection")
        event = body.get("event")
        if not isinstance(event, dict):
            raise ChatProviderError("Missing event")
        app_id = slack_app_identifier(body.get("api_app_id"))
        if (
            event.get("type") not in {"app_mention", "message"}
            or event.get("subtype")
            or event.get("bot_id")
            or event.get("user") == config.bot_user_id
        ):
            return ChatIngress({"ok": True}, slack_app_id=app_id)
        # Public channel messages require an explicit app mention subscription.
        if event.get("type") == "message" and event.get("channel_type") != "im":
            return ChatIngress({"ok": True}, slack_app_id=app_id)
        inbound = ChatInbound(
            event_id=_string(body.get("event_id"), "event ID"),
            user_id=_string(event.get("user"), "user ID"),
            channel_id=_string(event.get("channel"), "channel ID"),
            text=_string(event.get("text"), "message", MAX_MESSAGE_CHARS),
            is_private=event.get("channel_type") == "im",
            thread_id=str(event.get("thread_ts") or event.get("ts") or ""),
        )
        return ChatIngress({"ok": True}, inbound, slack_app_id=app_id)
    if config.provider == "discord":
        timestamp = headers.get("x-signature-timestamp", "")
        _timestamp(timestamp, now)
        try:
            key = Ed25519PublicKey.from_public_bytes(
                bytes.fromhex(config.verification_secret)
            )
            key.verify(
                bytes.fromhex(headers.get("x-signature-ed25519", "")),
                timestamp.encode() + raw,
            )
        except (ValueError, InvalidSignature) as exc:
            raise ChatProviderError("Invalid provider signature") from exc
        body = _object(raw)
        if body.get("type") == 1:
            return ChatIngress({"type": 1})
        if body.get("guild_id") != config.workspace_id:
            raise ChatProviderError("Server does not match connection")
        if body.get("type") != 2:
            raise ChatProviderError("Unsupported interaction")
        command = _mapping(body.get("data"), "command")
        if command.get("name") != "preloop":
            raise ChatProviderError("Unsupported command")
        options = command.get("options", [])
        if (
            not isinstance(options, list)
            or len(options) > 25
            or any(not isinstance(item, dict) for item in options)
        ):
            raise ChatProviderError("Invalid command options")
        text = next(
            (item.get("value") for item in options if item.get("name") == "message"),
            None,
        )
        member = _mapping(body.get("member"), "member")
        user = _mapping(member.get("user"), "member user")
        if user.get("bot"):
            return ChatIngress({"type": 4, "data": {"content": "Ignored", "flags": 64}})
        inbound = ChatInbound(
            event_id=_string(body.get("id"), "interaction ID"),
            user_id=_string(user.get("id"), "user ID"),
            channel_id=_string(body.get("channel_id"), "channel ID"),
            text=_string(text, "message", MAX_MESSAGE_CHARS),
            is_private=False,
        )
        return ChatIngress(
            {"type": 4, "data": {"content": "I'll reply privately.", "flags": 64}},
            inbound,
        )
    if config.provider == "mattermost":
        if headers.get("content-type", "").split(";")[0] == "application/json":
            from preloop.services.mattermost_approvals import verify_context

            body = _object(raw)
            verify_context(config, body)
            return ChatIngress({}, interaction=body)
        if not config.verification_secret:
            raise ChatProviderError("Invalid request")
        # Mattermost slash commands use a per-command verification token. The
        # immutable trigger/post ID is also persisted for replay deduplication.
        try:
            form = parse_qs(raw.decode(), strict_parsing=True, max_num_fields=40)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ChatProviderError("Invalid command body") from exc
        if any(len(values) != 1 for values in form.values()):
            raise ChatProviderError("Ambiguous command fields")
        body = {key: values[0] for key, values in form.items()}
        if not hmac.compare_digest(config.verification_secret, body.get("token", "")):
            raise ChatProviderError("Invalid provider token")
        if body.get("team_id") != config.workspace_id:
            raise ChatProviderError("Team does not match connection")
        if body.get("user_id") == config.bot_user_id:
            return ChatIngress({"response_type": "ephemeral", "text": "Ignored"})
        inbound = ChatInbound(
            event_id=_string(body.get("trigger_id") or body.get("post_id"), "event ID"),
            user_id=_string(body.get("user_id"), "user ID"),
            channel_id=_string(body.get("channel_id"), "channel ID"),
            text=_string(body.get("text"), "message", MAX_MESSAGE_CHARS),
            is_private=False,
        )
        return ChatIngress(
            {"response_type": "ephemeral", "text": "I'll reply privately."}, inbound
        )
    raise ChatProviderError("Unsupported provider")


def validate_mattermost_url(value: str) -> str:
    """Require a configured HTTPS origin; message payloads never supply URLs."""
    try:
        parsed = urlparse(value)
        _ = parsed.port  # Validate malformed and out-of-range ports before network I/O.
    except ValueError as exc:
        raise ChatProviderError("Mattermost requires an HTTPS origin") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ChatProviderError("Mattermost requires an HTTPS origin")
    return value.rstrip("/")


async def discover_mattermost_bot_user_id(base_url: str, bot_token: str) -> str:
    """Read the token owner's user ID without sending any chat messages."""
    origin = validate_mattermost_url(base_url)
    try:
        from preloop.services.chat_network import pinned_mattermost_origin

        numeric, authority, hostname = await pinned_mattermost_origin(origin)
        async with (
            asyncio.timeout(10),
            httpx.AsyncClient(
                trust_env=False, verify=ssl.create_default_context()
            ) as client,
        ):
            async with client.stream(
                "GET",
                f"{numeric}/api/v4/users/me",
                headers={"Authorization": f"Bearer {bot_token}", "Host": authority},
                extensions={"sni_hostname": hostname},
                timeout=10,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise ChatProviderError("Mattermost refused identity lookup")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    raw.extend(chunk)
                    if len(raw) > MAX_EVENT_BYTES:
                        raise ChatProviderError(
                            "Mattermost identity response is too large"
                        )
                return _string(_object(bytes(raw)).get("id"), "bot user ID")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TimeoutError) as exc:
        raise ChatProviderError(
            "Could not identify the Mattermost bot. Check the server address "
            "and bot access token, or enter the bot user ID manually."
        ) from exc


async def send_private_reply(
    config: ChatProviderConfig,
    user_id: str,
    text: str,
    *,
    delivery_id: str,
    client: httpx.AsyncClient,
    channel_id: str = "",
    thread_id: str = "",
    service_url: str = "",
    conversation_id: str = "",
    receipt: dict[str, str] | None = None,
    link: tuple[str, str] | None = None,
    card: dict[str, Any] | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> str:
    """Open a verified recipient's DM and send a bounded, unmentioned reply.

    The caller owns durable delivery leases. A provider timeout is ambiguous and
    must not be blindly retried where the provider lacks an idempotency facility.
    """
    _string(user_id, "user ID")
    text = _string(text, "reply", MAX_MESSAGE_CHARS)
    if link and config.provider == "teams":
        card = {
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {
                "type": "AdaptiveCard",
                "version": "1.2",
                "body": [{"type": "TextBlock", "text": text, "wrap": True}],
                "actions": [
                    {"type": "Action.OpenUrl", "title": link[0], "url": link[1]}
                ],
            },
        }
    if config.provider == "teams":
        from preloop.services.teams_auth import (
            bot_token,
            service_url_allowed,
            request_json,
        )
        from email.utils import parsedate_to_datetime

        service_url = service_url or "https://smba.trafficmanager.net/teams/"
        if not service_url_allowed(service_url):
            raise ChatProviderError("Invalid Teams service URL")
        token = await bot_token(config, client)

        async def teams_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
            status, response_headers, data = await request_json(
                client,
                "POST",
                service_url.rstrip("/") + path,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            if status in {412, 429}:
                delay = 30.0
                value = response_headers.get("Retry-After", "")
                try:
                    delay = float(value)
                except ValueError:
                    try:
                        delay = parsedate_to_datetime(value).timestamp() - time.time()
                    except (ValueError, TypeError, OverflowError):
                        pass
                import math

                if not math.isfinite(delay):
                    delay = 30.0
                raise ChatProviderRetryError(max(1, min(delay, 3600)))
            if status == 403:
                raise TeamsInstallRequiredError(TEAMS_INSTALL_ERROR)
            if status >= 500:
                raise httpx.HTTPError("Teams delivery outcome is uncertain")
            if not 200 <= status < 300:
                raise ChatProviderError("Teams refused delivery")
            return data

        if not conversation_id:
            conversation = await teams_post(
                "/v3/conversations",
                {
                    "bot": {"id": "28:" + config.bot_user_id},
                    "members": [{"id": user_id}],
                    "isGroup": False,
                    "channelData": {"tenant": {"id": config.workspace_id}},
                },
            )
            conversation_id = _string(
                conversation.get("id"), "Teams conversation ID", 2048
            )
        if receipt is not None:
            receipt.update(service_url=service_url, conversation_id=conversation_id)
        result = await teams_post(
            "/v3/conversations/" + quote(conversation_id, safe="") + "/activities",
            {
                "type": "message",
                **(
                    {"attachments": [card], "summary": text}
                    if card
                    else {"textFormat": "plain", "text": text}
                ),
            },
        )
        return _string(result.get("id"), "Teams message ID")
    headers = {"Authorization": f"Bearer {config.bot_token}"}
    extensions: dict[str, Any] = {}

    async def post(url: str, payload: Any) -> dict[str, Any]:
        response = await client.post(
            url,
            json=payload,
            headers=headers,
            timeout=15,
            follow_redirects=False,
            extensions=extensions,
        )
        if response.status_code >= 500:
            raise httpx.HTTPStatusError(
                "Provider outcome is uncertain",
                request=response.request,
                response=response,
            )
        if response.is_error:
            raise ChatProviderError(f"Chat delivery failed ({response.status_code})")
        try:
            data = response.json()
        except ValueError as exc:
            raise ChatProviderError("Invalid provider response") from exc
        if not isinstance(data, dict) or data.get("ok") is False:
            raise ChatProviderError("Chat provider refused delivery")
        return data

    if config.provider == "slack":
        if channel_id:
            channel = _string(channel_id, "conversation")
        else:
            dm = await post(
                "https://slack.com/api/conversations.open", {"users": user_id}
            )
            channel = _string(
                _mapping(dm.get("channel"), "DM channel").get("id"), "DM channel"
            )
        result = await post(
            "https://slack.com/api/chat.postMessage",
            {
                "channel": channel,
                "text": text,
                "mrkdwn": False,
                **(
                    {
                        "blocks": [
                            {
                                "type": "section",
                                "text": {"type": "plain_text", "text": text},
                            },
                            {
                                "type": "actions",
                                "elements": [
                                    {
                                        "type": "button",
                                        "text": {"type": "plain_text", "text": link[0]},
                                        "url": link[1],
                                    }
                                ],
                            },
                        ]
                    }
                    if link
                    else {}
                ),
                "unfurl_links": False,
                "unfurl_media": False,
                "client_msg_id": delivery_id,
                **({"thread_ts": thread_id} if thread_id else {}),
            },
        )
        return _string(result.get("ts"), "message ID")
    if config.provider == "mattermost":
        from preloop.services.chat_network import pinned_mattermost_origin

        numeric, authority, hostname = await pinned_mattermost_origin(config.base_url)
        base = numeric + "/api/v4"
        headers["Host"] = authority
        extensions["sni_hostname"] = hostname
        dm = await post(base + "/channels/direct", [config.bot_user_id, user_id])
        channel = _string(dm.get("id"), "DM channel")
        result = await post(
            base + "/posts",
            {
                "channel_id": channel,
                "message": text,
                "pending_post_id": delivery_id,
                **({"props": {"attachments": attachments}} if attachments else {}),
            },
        )
        return _string(result.get("id"), "message ID")
    if config.provider == "discord":
        headers["Authorization"] = f"Bot {config.bot_token}"
        base = "https://discord.com/api/v10"
        dm = await post(base + "/users/@me/channels", {"recipient_id": user_id})
        channel = _string(dm.get("id"), "DM channel")
        if receipt is not None:
            receipt["channel_id"] = channel
        result = await post(
            base + f"/channels/{channel}/messages",
            {
                "content": text[:DISCORD_MESSAGE_CHARS],
                "allowed_mentions": {"parse": []},
                **({"embeds": attachments} if attachments else {}),
                "nonce": delivery_id.replace("-", "")[:25],
                "enforce_nonce": True,
            },
        )
        return _string(result.get("id"), "message ID")
    raise ChatProviderError("Unsupported provider")


async def edit_private_reply(
    config: ChatProviderConfig,
    address: dict[str, str],
    message_id: str,
    text: str,
    *,
    card: dict[str, Any] | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> None:
    """Replace the original bot DM using its provider-issued message address."""
    from preloop.services.chat_setup import provider_request

    message = quote(_string(message_id, "message ID"), safe="")
    if config.provider == "slack":
        from preloop.services.slack_approvals import slack_post

        await slack_post(
            config,
            "chat.update",
            channel=_string(address.get("channel_id"), "DM channel"),
            ts=message_id,
            text=text,
            blocks=[],
            parse="none",
        )
    elif config.provider == "mattermost":
        await provider_request(
            config,
            "PUT",
            f"/posts/{message}/patch",
            # Always replace the attachments: a closed prompt must lose its buttons.
            payload={"message": text, "props": {"attachments": attachments or []}},
            delivery=True,
        )
    elif config.provider == "discord":
        channel = quote(_string(address.get("channel_id"), "DM channel"), safe="")
        await provider_request(
            config,
            "PATCH",
            f"/channels/{channel}/messages/{message}",
            payload={
                "content": text,
                "allowed_mentions": {"parse": []},
                **({"embeds": attachments} if attachments is not None else {}),
            },
            delivery=True,
        )
    elif config.provider == "teams":
        from preloop.services.teams_auth import (
            bot_token,
            request_json,
            service_url_allowed,
        )

        origin = address.get("service_url", "")
        if not service_url_allowed(origin):
            raise ChatProviderError("Invalid Teams service URL")
        conversation = quote(
            _string(address.get("conversation_id"), "Teams conversation ID", 2048),
            safe="",
        )
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            token = await bot_token(config, client)
            status, _, _ = await request_json(
                client,
                "PUT",
                f"{origin.rstrip('/')}/v3/conversations/{conversation}/activities/{message}",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "type": "message",
                    "id": message_id,
                    **(
                        {"attachments": [card], "summary": text}
                        if card
                        else {"textFormat": "plain", "text": text, "attachments": []}
                    ),
                },
            )
            if status == 429:
                raise ChatProviderRetryError(30)
            if status >= 500:
                raise httpx.HTTPError("Teams update unavailable")
            if not 200 <= status < 300:
                raise ChatProviderError("Teams refused the update")
    else:
        raise ChatProviderError("Unsupported private message update")


def conversation_scope(
    provider: str, external_user_id: str, payload: Mapping[str, Any]
) -> str:
    """Slack channel conversations belong to threads; private replies to users."""
    if provider == "slack" and not payload.get("private"):
        return f"thread:{payload.get('channel_id', '')}:{payload.get('thread_id', '')}"
    return f"dm:{external_user_id}"


def external_command(provider: str, command: str, *, direct: bool = False) -> str:
    """Render an internal slash command in the provider's supported input UI."""
    if provider in {"slack", "teams"} or (provider == "mattermost" and direct):
        return command.lstrip("/")
    if provider == "mattermost":
        return "/preloop " + command
    return "/preloop message:" + command
