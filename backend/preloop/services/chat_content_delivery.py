"""Expand only the outgoing provider card, never its fallback or queued copy."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_approval_request, crud_chat
from preloop.services.chat_approval_context import (
    CONTENT_PREVIEW,
    approval_arguments,
    content_allowed,
    content_settings,
    formatted_argument,
    shorten,
)
from preloop.services.slack_approvals import ordinary_call, plain


def _preview(request: models.ApprovalRequest) -> str:
    """Bound a link-only card and mark every omission explicitly."""
    values = []
    for arg in approval_arguments(request, show_content=True):
        if arg.content:
            values.append(f"{arg.name}\n{formatted_argument(arg)[0]}")
    text = "\n\n".join(values)
    preview = shorten(text, CONTENT_PREVIEW)
    if preview != text:
        preview += "\nShortened. Open the request in Preloop to read it all."
    return preview


def fenced(text: str) -> str:
    """Literal Markdown for providers that parse links and chat mentions."""
    safe = text.replace("@", "@\u200b").replace("`", "`\u200b")
    return f"```\n{safe}\n```"


def channel_message(
    provider: str, payload: dict[str, Any], request: models.ApprovalRequest
) -> dict[str, Any]:
    """Expand a workflow webhook copy without changing notification text."""
    from preloop.services.teams_webhook import with_content

    if not ordinary_call(request) or not (preview := _preview(request)):
        return payload
    message = deepcopy(payload)
    if provider == "slack" and "blocks" in message:
        blocks = message["blocks"]
        blocks[:] = [
            b
            for b in blocks
            if "hidden, open in Preloop" not in b.get("text", {}).get("text", "")
        ]
        blocks.insert(-1, {"type": "section", "text": plain(preview)})
    elif provider == "mattermost" and message.get("attachments"):
        message["text"] = "\n".join(
            line
            for line in message["text"].splitlines()
            if "hidden, open in Preloop" not in line
        )
        message["attachments"][0]["text"] = fenced(preview)
    elif provider == "teams" and message.get("attachments"):
        message["attachments"][0] = with_content(message["attachments"][0], preview)
    else:
        return payload
    return message


def workflow_body(
    db_factory: Callable[[], Session],
    route: tuple[UUID, UUID, UUID, str],
    url: str,
    body: bytes,
) -> bytes:
    """Expand a workflow webhook after the send slot opens and before signing."""
    from preloop.services.event_webhooks.approval_shim import resolve_webhook_target

    account_id, workflow_id, request_id, provider = route
    with db_factory() as db:
        account = crud_account.get(db, id=account_id)
        if not account or not content_settings(account)["channels"]:
            return body
        request = crud_approval_request.get(
            db, id=request_id, account_id=str(account_id)
        )
        if (
            not request
            or request.approval_workflow_id != workflow_id
            or request.status != "pending"
            or request.arguments_version
            or resolve_webhook_target(request.approval_workflow) != (provider, url)
            or not content_allowed(db, account, request, direct=False)
        ):
            return body
        payload = json.loads(body)
        message = channel_message(provider, payload, request)
        if message is payload:
            return body
        return json.dumps(message, separators=(",", ":")).encode()


def private_presentation(
    db: Session,
    connection: models.ChatConnection,
    row: models.ChatWork,
) -> dict[str, Any]:
    """Rebuild a permitted card at send, acknowledgment, retry and close.

    Only the version number travels with the original concealed presentation.
    A later edit cannot add content to a previously concealed or legacy post.
    """
    from preloop.services import mattermost_approvals, teams_webhook
    from preloop.services.chat_assistant import ChatBroker

    stored = row.payload.get("approval_presentation", {})
    if row.provider_message_id and "content_version" not in row.payload:
        return stored
    account = crud_account.get(db, id=connection.account_id)
    if not account or not content_settings(account)["direct_messages"]:
        return stored
    actor = crud_chat.principal(db, connection, row.external_user_id)
    request = crud_approval_request.get(
        db, id=UUID(row.payload["approval_request_id"]), account_id=str(account.id)
    )
    if (
        actor is None
        or str(actor.id) != row.payload.get("actor_id")
        or request is None
        or not ordinary_call(request)
        or request.arguments_version
        != row.payload.get("content_version", row.payload.get("delivery_version", 0))
        or (
            request.status == "pending"
            and not crud_chat.eligible_approver(db, actor, request.id)
        )
        or not content_allowed(db, account, request, direct=True, actor=actor)
    ):
        return stored
    ChatBroker(db, connection, row.external_user_id, None).authorize_resource(
        "approval_request", str(request.id), "view_approvals"
    )
    preview = _preview(request)
    if not preview:
        return stored
    result = {**stored, "content_version": request.arguments_version}
    if stored.get("mattermost"):
        card = mattermost_approvals.prepare(
            db,
            request,
            actor,
            recipients=row.payload.get("chat_recipient_context", ""),
            show_content=True,
        )
        if card:
            result["mattermost"] = card
    elif connection.provider == "mattermost":
        result["attachments"] = [
            {"text": fenced(preview), "fallback": "Open in Preloop"}
        ]
    elif connection.provider == "discord":
        result["attachments"] = [{"description": fenced(preview)}]
    elif stored.get("card") and connection.provider == "teams":
        result["card"] = teams_webhook.with_content(stored["card"], preview)
    return result
