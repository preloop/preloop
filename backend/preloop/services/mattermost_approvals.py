"""Mattermost approval cards with buttons that decide in place.

A bot may attach buttons to its own posts. When a member presses one, the
Mattermost server (never the member's client) posts the press to Preloop with
the member's user ID and the context stored on the button. Mattermost does not
sign that request and does not reveal the context to clients, so the context
carries an HMAC that only Preloop can create. It is bound to one delivered copy
of one request. The member still has to be the linked recipient of that copy
and an eligible approver, and the decision goes through the console endpoint.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from preloop.api.auth.permissions import has_permission
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account_halt,
    crud_api_key,
    crud_approval_request,
    crud_chat,
)
from preloop.models.db.session import end_read_transaction
from preloop.services.approval_attribution import visible_requester
from preloop.services.approval_edit import edits_of
from preloop.services.approval_review import note_fields
from preloop.services.chat_approval_context import (
    BATCH_LABEL,
    CHANGED_LABEL,
    CONTENT_PREVIEW,
    approval_arguments,
    call_title,
    formatted_argument,
    rule_reason,
    approval_context_for_request,
    escape_chat_markdown,
    shorten,
)
from preloop.services.chat_assistant import ChatBroker
from preloop.services.chat_providers import (
    ChatProviderConfig,
    ChatProviderError,
    edit_private_reply,
)
from preloop.services.approval_service import requires_reason
from preloop.services.slack_approvals import console_url, ordinary_call
from preloop.utils.redaction import CONFIG_REDACTED, REDACTED_STRING
from sqlalchemy.orm import Session

ACTIONS = {"approve": "Approve", "decline": "Deny"}
REASON_REQUIRED = "A reason is required. Open the request in Preloop to decide."
CLOSED = (
    "This request is closed, you already answered it, or you are not an "
    "eligible approver."
)
FAILED = (
    "Preloop did not accept this decision. Open the request in Preloop to review "
    "its status and permissions."
)
CHANGED = (
    "An approver changed the arguments after this message was sent. Nothing was "
    "decided. Open the request in Preloop to read the new values."
)
_MAX_ARGUMENTS = 8
# Semantic state colors from DESIGN.md.
_COLORS = {"pending": "#F2A93B", "approved": "#26D962", "declined": "#FF5D5D"}
_CLOSED_COLOR = "#71717a"


def callbacks_supported() -> bool:
    """Whether a Mattermost server could reach this instance's public URL.

    An instance on a loopback address keeps the link-only prompt, because a
    button there can only fail.
    """
    parsed = urlparse(str(settings.preloop_url))
    host = parsed.hostname or ""
    if parsed.scheme != "https" or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return bool(host)


def _signature(config: ChatProviderConfig, receipt: str, action: str) -> str:
    """Bind a button to its delivery; rotating the bot token revokes it."""
    key = hashlib.sha256(
        b"preloop:mattermost-approval:"
        + settings.security.secret_key.encode()
        + b":"
        + config.bot_token.encode()
    ).digest()
    message = "\n".join((config.workspace_id, receipt, action)).encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def verify_context(config: ChatProviderConfig, body: dict[str, Any]) -> None:
    """Authenticate a button press before any of its fields are trusted."""
    context = body.get("context")
    if not isinstance(context, dict):
        raise ChatProviderError("Missing action context")
    receipt, action, signature = (
        context.get(key) for key in ("receipt", "action", "signature")
    )
    if (
        not all(isinstance(v, str) and v for v in (receipt, action, signature))
        or action not in ACTIONS
        or not hmac.compare_digest(
            _signature(config, receipt, action).encode(), signature.encode()
        )
    ):
        raise ChatProviderError("Invalid provider signature")


def _literal(value: str, limit: int | None = None) -> str:
    """Show agent and operator text without links, formatting or mentions."""
    if limit is not None:
        value = shorten(value, limit)
    return escape_chat_markdown(value).replace("@", "@\u200b")


def approval_card(
    request: models.ApprovalRequest,
    *,
    requester: str | None = None,
    api_key_name: str | None = None,
    recipients: str = "",
    show_content: bool = False,
) -> tuple[str, dict[str, Any], bool]:
    """Render the facts the Slack message shows, from the same builders.

    Returns:
        The post text, the attachment without its buttons, and whether the
        post summarizes the arguments.
    """
    headline, rows = approval_context_for_request(
        request, api_key_name=api_key_name, requester=requester
    )
    facts = dict(rows)
    note = (request.rule_context or {}).get("connection_note_review") is True
    args = [] if note else approval_arguments(request, show_content=show_content)
    hidden: list[str] = []
    shortened: list[str] = []
    fields: list[dict[str, Any]] = []

    def field(label: str, value: str, *, short: bool = False) -> None:
        fields.append({"title": label, "value": value, "short": short})

    if note:
        for label, value in note_fields(request.tool_args or {}):
            field(label, _literal(value, 4000))
    else:
        headline = call_title(facts.get("Tool", ""))
        caller = facts.get("Agent") or facts.get("API key")
        if caller:
            field("Asked by", _literal(caller))
        if facts.get("Agent reason"):
            field("Agent reason", _literal(facts["Agent reason"], 500))
        facts["Explanation"] = rule_reason(
            {
                "rule_name": (request.rule_context or {}).get("rule_name"),
                "explanation": facts.get("Explanation"),
            }
        )
        if facts.get(BATCH_LABEL):
            field(BATCH_LABEL, _literal(facts[BATCH_LABEL]))
    if facts.get(CHANGED_LABEL):
        field(CHANGED_LABEL, _literal(facts[CHANGED_LABEL], 900))
    for index, arg in enumerate(args):
        if index >= _MAX_ARGUMENTS:
            hidden.append(arg.name)
            continue
        if arg.withheld or REDACTED_STRING in arg.value or CONFIG_REDACTED in arg.value:
            hidden.append(arg.name)
            if not arg.value:
                continue
        formatted, code = formatted_argument(arg)
        if "hidden, open in Preloop" in formatted and arg.name not in hidden:
            hidden.append(arg.name)
        preview = shorten(formatted, CONTENT_PREVIEW if arg.content else 300)
        title = shorten(arg.name, 60)
        if preview != formatted or title != arg.name:
            shortened.append(arg.name)
        value = _literal(preview) or '""'
        if code:
            # A literal fence in an argument cannot close the code block.
            from preloop.services.chat_content_delivery import fenced

            value = fenced(preview)
        # Field titles are rendered as plain text.
        field(
            title.replace("@", "@\u200b"),
            value,
            short=len(value) <= 40 and "\n" not in value,
        )
    if hidden:
        field("Not shown here", _literal(", ".join(hidden), 1500))
    if shortened:
        field("Shortened", _literal(", ".join(shortened), 1500))
    for label, limit in (
        ("Statements", 1500),
        ("Requests", 1500),
        ("Tool", 200),
        ("Server", 200),
        ("Rule", 200),
        ("Explanation", 300),
    ):
        if facts.get(label) and not (note and label in {"Tool", "Server"}):
            field(label, _literal(facts[label], limit))
    if request.expires_at:
        notice = getattr(request, "timeout_approval_notice", None)
        deadline = f"{request.expires_at:%Y-%m-%d %H:%M} UTC"
        field(
            "Deadline",
            _literal(notice, 300)
            if isinstance(notice, str)
            else f"{deadline}. If nobody answers, the call is refused.",
        )
    if recipients:
        # Display names belong to other members, so they are text as well.
        field("Recipients", _literal(recipients, 300))
    link = console_url(f"/console/approval/{request.id}")
    attachment: dict[str, Any] = {
        "fallback": headline.replace("@", "@\u200b"),
        "color": _COLORS["pending"],
        "fields": fields,
    }
    return (
        f"**{_literal(headline, 300)}** · [Open in Preloop]({link})",
        attachment,
        bool(note or hidden or shortened),
    )


def prepare(
    db: Session,
    request: models.ApprovalRequest | None,
    user: models.User,
    *,
    recipients: str = "",
    show_content: bool = False,
) -> dict[str, Any] | None:
    """Build the stored card, or None when the link-only prompt must be used.

    Questions, held content, runner consent and external decisions keep their
    existing prompt, as they need more than an approve or deny.
    """
    if request is None or not callbacks_supported() or not ordinary_call(request):
        return None
    api_key = (
        crud_api_key.get(db, id=request.api_key_id, account_id=str(request.account_id))
        if request.api_key_id and not request.managed_agent_name
        else None
    )
    text, attachment, summary = approval_card(
        request,
        requester=visible_requester(db, request, user),
        api_key_name=api_key.name if api_key else None,
        recipients=recipients,
        show_content=show_content,
    )
    return {
        "text": text,
        "attachment": attachment,
        "review": summary,
        "require_reason": requires_reason(request),
        # The arguments on this card. An approval of it covers no others.
        "arguments_version": len(edits_of(request)),
    }


def live_attachments(
    config: ChatProviderConfig,
    connection_id: UUID,
    receipt: UUID,
    card: dict[str, Any],
    *,
    notice: str = "",
) -> list[dict[str, Any]]:
    """Add the buttons for one delivered copy."""
    if card.get("require_reason"):
        return [{**card["attachment"], "text": REASON_REQUIRED}]
    actions = []
    for action, name in ACTIONS.items():
        actions.append(
            {
                "id": action,
                "type": "button",
                "name": name,
                "style": "danger" if action == "decline" else "primary",
                "integration": {
                    "url": console_url(f"/api/v1/chat/ingress/{connection_id}"),
                    "context": {
                        "receipt": str(receipt),
                        "action": action,
                        "signature": _signature(config, str(receipt), action),
                    },
                },
            }
        )
    if card.get("review"):
        summary = "This is a summary. Open the request in Preloop to see everything."
        notice = f"{notice}\n\n{summary}" if notice else summary
    return [
        {
            **card["attachment"],
            **({"text": notice} if notice else {}),
            "actions": actions,
        }
    ]


def closed_attachments(
    card: dict[str, Any], status: str, outcome: str
) -> list[dict[str, Any]]:
    """Keep the facts, replace the buttons with the outcome."""
    return [
        {
            **card["attachment"],
            "fields": [
                item
                for item in card["attachment"]["fields"]
                if item["title"] != "Deadline"
            ],
            "color": _COLORS.get(status, _CLOSED_COLOR),
            "text": f"**{outcome}**",
        }
    ]


def handle_action(
    db: Session, connection: models.ChatConnection, body: dict[str, Any]
) -> dict[str, Any]:
    """Queue the decision of a verified press and take the buttons away.

    Raises:
        ChatProviderError: If the press does not match the delivered copy.
    """
    context = body["context"]
    try:
        receipt = UUID(context["receipt"])
        user_id, post_id = body["user_id"], body["post_id"]
        row = crud_chat.work.get(db, id=receipt, account_id=str(connection.account_id))
        if (
            row is None
            or row.connection_id != connection.id
            or not row.provider_message_id
            or row.provider_message_id != post_id
            or row.external_user_id != user_id
        ):
            raise ValueError()
        request_id = UUID(row.payload["approval_request_id"])
        card = row.payload["approval_presentation"]["mattermost"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ChatProviderError("Invalid Mattermost action") from exc
    approved = context["action"] == "approve"
    actor = crud_chat.principal(db, connection, user_id)
    request = crud_approval_request.get(
        db, id=request_id, account_id=str(connection.account_id)
    )
    if (
        actor is None
        or request is None
        or row.payload.get("actor_id") != str(actor.id)
        or (
            request.expires_at
            and request.expires_at <= datetime.utcnow()
            and not crud_account_halt.approval_frozen(
                db, request.account_id, request.expires_at
            )
        )
        or not has_permission(actor, "view_approvals", db)
        or not has_permission(actor, "decide_approvals", db)
        or not crud_chat.eligible_approver(db, actor, request_id)
        or any(
            str(vote.get("user_id")) == str(actor.id)
            for vote in request.responses or []
        )
    ):
        return {"ephemeral_text": CLOSED}
    # An existing post can still have buttons after a policy change.
    if requires_reason(request):
        return {"ephemeral_text": REASON_REQUIRED}
    from preloop.services.chat_content_delivery import private_presentation

    card = private_presentation(db, connection, row)["mattermost"]
    press = body.get("trigger_id")
    if not isinstance(press, str) or not press:
        press = str(uuid4())
    crud_chat.receive(
        db,
        connection=connection,
        external_user_id=user_id,
        event_id="mattermost-action:" + hashlib.sha256(press.encode()).hexdigest(),
        # Mattermost applies the update below before the worker's final edit.
        next_attempt_at=datetime.utcnow() + timedelta(seconds=1),
        payload={
            "mattermost_decision": str(request_id),
            "receipt_id": str(receipt),
            "approved": approved,
            "arguments_version": card.get("arguments_version", 0),
            "actor_id": str(actor.id),
        },
    )
    return {
        "update": {
            "message": card["text"],
            "props": {
                "attachments": closed_attachments(
                    card, "pending", "Approving…" if approved else "Denying…"
                )
            },
        }
    }


async def decide(
    db: Session,
    connection: models.ChatConnection,
    config: ChatProviderConfig,
    row: models.ChatWork,
    app: Any,
) -> None:
    """Use the console endpoint with the live linked identity."""
    actor = crud_chat.principal(db, connection, row.external_user_id)
    if not actor or str(actor.id) != row.payload["actor_id"]:
        crud_chat.transition(db, row, "cancelled", last_error="Linked identity changed")
        return
    request_id = UUID(row.payload["mattermost_decision"])
    receipt_id = UUID(row.payload["receipt_id"])
    crud_chat.transition(db, row, "acting")
    try:
        broker = ChatBroker(db, connection, row.external_user_id, app)
        broker.approval_button = (request_id, actor.id)
        await broker.request(
            "POST",
            f"/api/v1/approval-requests/{request_id}/decide",
            "decide_approvals",
            {
                "approved": row.payload["approved"],
                "comment": "",
                **(
                    {"arguments_version": row.payload["arguments_version"]}
                    if row.payload["approved"]
                    and row.payload.get("arguments_version") is not None
                    else {}
                ),
            },
        )
    except Exception as error:
        # Whatever went wrong, a post stuck on "Approving…" would hide a request
        # that still waits. A second press is safe: one member has one vote.
        changed = (
            row.payload["approved"]
            and isinstance(error, HTTPException)
            and error.status_code == 409
        )
        await _restore(
            db, connection, config, receipt_id, notice=CHANGED if changed else FAILED
        )
        raise
    crud_chat.wake_slack_approval(db, receipt_id)
    crud_chat.transition(db, row, "delivered")


async def _restore(
    db: Session,
    connection: models.ChatConnection,
    config: ChatProviderConfig,
    receipt_id: UUID,
    *,
    notice: str = FAILED,
) -> None:
    """Give the buttons back after a refusal, and say the vote was not saved."""
    receipt = crud_chat.work.get(
        db, id=receipt_id, account_id=str(connection.account_id)
    )
    if receipt is None or receipt.status != "pending":
        # The final state of this copy was already written.
        return
    from preloop.services.chat_content_delivery import private_presentation

    card = private_presentation(db, connection, receipt)["mattermost"]
    message_id = receipt.provider_message_id
    attachments = live_attachments(
        config, connection.id, receipt_id, card, notice=notice
    )
    crud_chat.wake_slack_approval(db, receipt_id)
    end_read_transaction(db)
    try:
        await edit_private_reply(
            config, {}, message_id, card["text"], attachments=attachments
        )
    except (ChatProviderError, httpx.HTTPError, TimeoutError):
        # The copy still links to the request, and the next check closes it.
        return
