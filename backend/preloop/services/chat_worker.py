"""Run with python -m preloop.services.chat_worker; no in-process-only jobs."""

from __future__ import annotations
import asyncio
import hashlib
import logging
import os
import ssl
import time
from datetime import datetime, timedelta
from itertools import islice
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.models import models
from preloop.models.crud import crud_chat
from preloop.models.db.session import end_read_transaction, get_session_factory
from preloop.services.chat_assistant import (
    ChatBroker,
    ChatReadDeferredError,
    authentication_refusal_reason,
)
from preloop.services.chat_providers import (
    ChatProviderError,
    DISCORD_MESSAGE_CHARS,
    LINKED_APPROVER_AUTH_ERROR,
    ChatProviderRetryError,
    TeamsInstallRequiredError,
    TEAMS_INSTALL_ERROR,
    send_private_reply,
    external_command,
)
from preloop.services.chat_setup import SlackCredentialError, SlackDeliveryError
from preloop.api.endpoints.chat import provider_config
from preloop.api.auth.permissions import has_permission

logger = logging.getLogger(__name__)

STORED_RESPONSE_REVALIDATION_LIMIT = 12


def defer_stored_response(db: Session, row: models.ChatWork) -> None:
    """Bound safe read retries and retain exhausted answers for inspection."""
    failures = row.payload.get("revalidation_failures", 0) + 1
    exhausted = failures >= STORED_RESPONSE_REVALIDATION_LIMIT
    delay = min(300, 30 * 2 ** min(failures - 1, 4))
    crud_chat.transition(
        db,
        row,
        "failed" if exhausted else "reply_ready",
        attempts=0,
        lease_until=None,
        payload={**row.payload, "revalidation_failures": failures},
        next_attempt_at=datetime.utcnow() + timedelta(seconds=delay),
        last_error=(
            "Stored response revalidation retry limit reached; "
            "response retained for inspection"
            if exhausted
            else "Waiting to revalidate stored response"
        ),
    )
    if exhausted:
        logger.warning("Stored chat response %s exhausted revalidation retries", row.id)


def _watch_approval(db: Session, row: models.ChatWork, **values: Any) -> None:
    """Check a delivered private message again until its request is terminal."""
    crud_chat.transition(
        db,
        row,
        "pending",
        attempts=0,
        lease_until=None,
        next_attempt_at=datetime.utcnow() + timedelta(seconds=10),
        **values,
    )


async def _personal_approval_due(
    db: Session, connection: models.ChatConnection, row: models.ChatWork, app: Any
) -> bool:
    """Recheck delivery consent and reconcile an existing provider message."""
    from preloop.models.crud import crud_approval_request, crud_account_halt
    from preloop.services.chat_providers import edit_private_reply

    request_id = UUID(
        row.payload.get("slack_approval") or row.payload["approval_request_id"]
    )
    user = crud_chat.principal(db, connection, row.external_user_id)
    identity = crud_chat.identity(
        db, connection.id, external_user_id=row.external_user_id
    )
    request = crud_approval_request.get(
        db, id=request_id, account_id=str(connection.account_id)
    )
    reason = None
    if user is None or str(user.id) != row.payload["actor_id"] or identity is None:
        reason = "Linked identity is no longer available"
    elif not row.provider_message_id and not identity.approval_notifications:
        reason = "Personal approval notifications were turned off"
    elif not has_permission(user, "decide_approvals", db):
        reason = "Approver permission revoked"
    elif request is None:
        reason = "Approval request is no longer available"
    else:
        try:
            ChatBroker(db, connection, row.external_user_id, app).authorize_resource(
                "approval_request", str(request_id), "view_approvals"
            )
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
            reason = "Approval request is no longer visible to this member"
    if reason is None and not row.provider_message_id and request and user:
        from preloop.models.crud.approval_bypass import crud_approval_bypass

        from preloop.services.notification_dispatch import allowed_note_reviewer

        if not allowed_note_reviewer(db, request, user):
            reason = "Approver no longer eligible"
        elif crud_approval_bypass.get_active_for_user(
            db,
            account_id=request.account_id,
            user_id=user.id,
            managed_agent_id=request.managed_agent_id,
        ):
            reason = "Personal notifications muted"
        elif row.payload.get(
            "delivery_phase"
        ) == "initial" and request.arguments_version != row.payload.get(
            "delivery_version", 0
        ):
            reason = "Question replaced"
        elif (
            row.payload.get("delivery_phase", "").startswith("edit:")
            and row.payload["delivery_phase"] != f"edit:{request.arguments_version}"
        ):
            reason = "Question replaced"
        elif row.payload.get("delivery_channel"):
            from preloop.services.notification_dispatch import (
                alerts_enabled,
                approval_kind,
                settings_for,
            )

            rules = settings_for(
                db, request.account_id, request.approval_workflow, request.execution_id
            )
            if not alerts_enabled(rules, approval_kind(request)):
                reason = "Personal approval notifications were turned off"
    if reason is None:
        assert request is not None and user is not None
        status = request.status
        if (
            status == "pending"
            and getattr(request, "timeout_decision", None) != "approve"
            and request.expires_at
            and request.expires_at <= datetime.utcnow()
            and not crud_account_halt.approval_frozen(
                db, request.account_id, request.expires_at
            )
        ):
            status = "expired"
        voted = any(
            str(vote.get("user_id")) == str(user.id) for vote in request.responses or []
        )
        if status == "pending" and not crud_chat.eligible_approver(
            db, user, request_id
        ):
            reason = "Approver no longer eligible"
        elif not row.provider_message_id:
            if status != "pending":
                reason = f"Approval request already {status}"
            elif voted:
                reason = "Member already responded"
            else:
                return True
    if not row.provider_message_id:
        crud_chat.transition(db, row, "cancelled", last_error=reason)
        return False

    config = provider_config(connection)
    end_read_transaction(db)
    if reason is not None:
        try:
            await edit_private_reply(
                config,
                row.payload.get("delivery_address") or row.payload,
                row.provider_message_id,
                "This request is no longer available to you."
                if connection.provider == "slack"
                else "This Preloop request is no longer available to you.",
                **(
                    {"attachments": []}
                    if connection.provider == "discord"
                    and "content_version" in row.payload
                    else {}
                ),
            )
        except ChatProviderRetryError:
            raise
        except ChatProviderError:
            logger.warning("Could not close cancelled private approval %s", row.id)
        crud_chat.transition(db, row, "cancelled", last_error=reason)
        return False
    if connection.provider == "slack":
        return True
    assert request is not None
    if status != "pending" or (voted and not row.payload.get("prompt_closed")):
        final = (
            "automatically approved at timeout"
            if getattr(request, "auto_approved_reason", None) == "timeout"
            else "no answer, default applied"
            if getattr(request, "auto_approved_reason", None) == "question_default"
            else status
        )
        from preloop.services.approval_outcome import read_approval_outcome
        from preloop.services.chat_approval_context import escape_chat_markdown

        outcome = (
            read_approval_outcome(db, request)
            if status in {"approved", "declined"}
            else None
        )
        if outcome and outcome.decided_by and final in {"approved", "declined"}:
            final += (
                " by "
                + escape_chat_markdown(outcome.decided_by).replace("@", "@\u200b")[:160]
            )
        if (
            status == "approved"
            and (request.rule_context or {}).get("connection_note_review") is True
            and request.execution_notice
        ):
            final += ". " + request.execution_notice.rstrip(".")
        if connection.provider == "mattermost" and status in {"approved", "declined"}:
            from preloop.services.continuation import chat_result

            if delivery := chat_result(request):
                final += ". " + delivery.rstrip(".")
        text = (
            f"Preloop approval {request_id}: {final}."
            if status != "pending"
            else f"Your response to {request_id} was recorded. Waiting for other approvers."
        )
        from preloop.services.chat_content_delivery import private_presentation

        presentation = private_presentation(db, connection, row)
        if presentation.get("details"):
            from preloop.services.chat_approval_context import shorten

            text = shorten(text + "\n" + presentation["details"], DISCORD_MESSAGE_CHARS)
        address = row.payload.get("delivery_address", {})
        end_read_transaction(db)
        card = presentation.get("card")
        update: dict[str, Any] = {}
        edited_text = text
        if "attachments" in presentation:
            update["attachments"] = presentation["attachments"]
        elif connection.provider == "discord" and "content_version" in row.payload:
            # Discord PATCH preserves an omitted embed even after revocation.
            update["attachments"] = []
        if mattermost_card := presentation.get("mattermost"):
            from preloop.services.mattermost_approvals import closed_attachments

            edited_text = mattermost_card["text"]
            update["attachments"] = closed_attachments(
                mattermost_card,
                status,
                final[:1].upper() + final[1:]
                if status != "pending"
                else "Your response was recorded. Waiting for other approvers.",
            )
        if card and connection.provider == "teams":
            from copy import deepcopy

            card = deepcopy(card)
            content = card["content"]
            content["actions"] = [
                action
                for action in content["actions"]
                if action["title"] == "Open in Preloop"
            ]
            content["body"] = content["body"][:2] + [
                block
                for block in content["body"][2:]
                if block["type"] == "RichTextBlock"
            ]
            content["body"][1]["facts"][-1]["value"] = (
                final[:1].upper() + final[1:]
                if status != "pending"
                else "Your response was recorded"
            )
            update["card"] = card
        try:
            await edit_private_reply(
                config, address, row.provider_message_id, edited_text, **update
            )
        except ChatProviderRetryError:
            raise
        except ChatProviderError:
            # The original post can be unavailable for editing. A follow-up
            # in the same private conversation can still close the prompt.
            crud_chat.transition(db, row, "sending")
            end_read_transaction(db)
            async with httpx.AsyncClient(
                trust_env=False, verify=ssl.create_default_context()
            ) as client:
                await send_private_reply(
                    config,
                    row.external_user_id,
                    text,
                    delivery_id=str(uuid5(NAMESPACE_URL, f"{row.id}:{status}")),
                    client=client,
                    **(address if connection.provider == "teams" else {}),
                    **update,
                )
    if status == "pending":
        _watch_approval(
            db, row, payload={**row.payload, "prompt_closed": voted}, last_error=None
        )
    else:
        crud_chat.transition(db, row, "delivered", last_error=None)
    return False


def _approval_prompt(
    connection: models.ChatConnection,
    request_id: UUID,
    data: dict[str, Any],
    *,
    presentation: dict[str, Any] | None = None,
    requester: str | None = None,
) -> str:
    """Format the authorized approval or question for private chat."""
    from preloop.services.approval_attribution import notification_caller
    from preloop.services.chat_approval_context import (
        approval_context,
        chat_requester,
        escape_chat_markdown,
        shorten,
    )
    from preloop.services.chat_questions import question_lines
    from preloop.services.slack_approvals import console_url

    direct = (
        connection.provider == "mattermost"
        and not provider_config(connection).verification_secret
    )
    recorded = data.get("managed_agent_name") or ""
    agent_name = notification_caller(
        recorded or (data.get("agent") or {}).get("name"), requester
    )
    caller = chat_requester(agent_name)
    if connection.provider in {"mattermost", "discord", "teams"}:
        caller = escape_chat_markdown(caller).replace("@", "@\u200b")
    prefix = f"Asked by {caller}\n" if caller else ""
    if data.get("external_url"):
        return prefix + "Decide on the external service: " + data["external_url"]

    def command(verb: str, suffix: str = "") -> str:
        return external_command(
            connection.provider, f"/{verb} {request_id}{suffix}", direct=direct
        )

    link = console_url(f"/console/approval/{request_id}")
    if data.get("auto_approved_reason") == "timeout":
        return f"{prefix}Preloop approval {request_id} was automatically approved at timeout. {link}"
    if data.get("is_question"):
        lines, can_answer = question_lines(data)
        if connection.provider == "mattermost":
            lines = [line.replace("@", "@\u200b") for line in lines]
        if default_notice := data.get("timeout_approval_notice"):
            # It repeats an option the agent wrote.
            if connection.provider in {"mattermost", "discord", "teams"}:
                default_notice = escape_chat_markdown(default_notice).replace(
                    "@", "@\u200b"
                )
            lines.append(default_notice)
        if can_answer:
            lines.append(f"Reply with: {command('answer', ' ANSWER')}")
        prompt = prefix + "\n".join(["Preloop question", *lines, link])
        if connection.provider == "discord" and len(prompt) > DISCORD_MESSAGE_CHARS:
            return f"{prefix}Open Preloop to answer this question. {link}"
        return prompt
    if data.get("question_schema"):
        return f"{prefix}Preloop approval {request_id} needs your review. Open in Preloop: {link}"
    headline, rows = approval_context(
        tool_name=data.get("tool_name"),
        server_name=data.get("server_name"),
        summary=data.get("summary"),
        agent_reasoning=data.get("agent_reasoning"),
        rule_context=data.get("rule_context"),
        tool_args=data.get("tool_args"),
        agent_name=agent_name,
        api_key_name=(data.get("api_key") or {}).get("name"),
        argument_changes=data.get("argument_changes"),
    )
    rows = [
        (label, value)
        for label, value in rows
        if label not in {"Agent", "Tool", "API key"}
    ]
    note = (data.get("rule_context") or {}).get("connection_note_review") is True
    if note:
        from preloop.services.approval_review import note_fields

        headline = "Summary. Replace the note for all agents? Open the full comparison."
        rows = [
            (label, shorten(value, 4000))
            for label, value in note_fields(data.get("tool_args") or {})
        ]
    lines = [headline, *(f"{label}: {value}" for label, value in rows)]
    if note or connection.provider in {"mattermost", "discord"}:
        lines = [
            f"**{escape_chat_markdown(headline)}**",
            *(
                f"**{escape_chat_markdown(label)}:** {escape_chat_markdown(value)}"
                for label, value in rows
            ),
        ]
    notice = "\n".join(
        filter(
            None,
            (data.get("chat_recipient_context"), data.get("timeout_approval_notice")),
        )
    )
    if data.get("expires_at"):
        notice = "\n".join(filter(None, (notice, f"Expires {data['expires_at']}")))
    if connection.provider in {"mattermost", "discord"}:
        notice = escape_chat_markdown(notice).replace("@", "@\u200b")
    deadline = f"{notice}\n" if notice else ""
    if note or connection.provider == "mattermost":
        lines = [line.replace("@", "@\u200b") for line in lines]
    if connection.provider == "mattermost":
        # Private links use the signed-in approver's credentials.
        actions = (
            f"[Approve]({link}?action=approve) · [Decline]({link}?action=decline) · "
            f"[Open in Preloop]({link})"
        )
    else:
        actions = (
            f"Approve: {command('approve')}\nDecline: {command('deny')}\n"
            f"Open in Preloop: {link}"
        )
    details = "\n".join(lines)
    if connection.provider == "discord":
        # Reserve space for the notice and actions before Discord's DM cap.
        details = shorten(details, DISCORD_MESSAGE_CHARS - len(deadline + actions) - 1)
    if presentation is not None:
        presentation["details"] = details
        if connection.provider == "teams":
            from preloop.services.teams_webhook import approval_card

            card = approval_card(
                escape_chat_markdown(headline),
                data.get("tool_name") or "",
                "pending",
                link,
                rows=[
                    (escape_chat_markdown(label), escape_chat_markdown(value))
                    for label, value in rows
                ],
                timeout_notice=notice,
            )["attachments"][0]
            card["content"]["body"][0].update(weight="Bolder", size="Medium")
            card["content"]["actions"] = [
                {"type": "Action.OpenUrl", "title": title, "url": url}
                for title, url in [
                    ("Approve", link + "?action=approve"),
                    ("Decline", link + "?action=decline"),
                    ("Open in Preloop", link),
                ]
            ]
            presentation["card"] = card
    return f"{details}\n{deadline}{actions}"


async def process_one(db: Session, app: Any) -> bool:
    """Claim one durable item; uncertain writes require operator inspection."""
    row = crud_chat.claim(db)
    if row is None:
        return False
    connection = crud_chat.connections.get(
        db, row.connection_id, account_id=str(row.account_id)
    )
    if connection is None or not connection.enabled:
        crud_chat.close_bindings(db, row.connection_id)
        crud_chat.transition(db, row, "cancelled", last_error="Connection disabled")
        return True
    config = provider_config(connection)
    if (
        connection.provider == "slack"
        and config.slack_token_expires_at
        and config.slack_token_expires_at <= time.time()
    ):
        crud_chat.transition(
            db,
            row,
            "failed" if row.attempts >= 3 else "pending",
            next_attempt_at=datetime.utcnow() + timedelta(seconds=30),
            last_error="Slack credentials expired; waiting for rotation or reinstall",
        )
        return True
    text = str(row.payload.get("text", ""))
    try:
        if row.payload.get("personal_approval"):
            if not await _personal_approval_due(db, connection, row, app):
                return True
        if connection.provider == "slack":
            from preloop.services.slack_approvals import deliver_approval, decide

            if row.payload.get("slack_approval"):
                await deliver_approval(db, connection, config, row, app)
                return True
            if row.payload.get("slack_decision"):
                await decide(db, connection, config, row, app)
                return True
        if row.payload.get("mattermost_decision"):
            from preloop.services import mattermost_approvals

            await mattermost_approvals.decide(db, connection, config, row, app)
            return True
        if row.reply is None:
            presentation: dict[str, Any] = {}
            if row.payload.get("link_digest") or text.startswith("/link "):
                # Linking proof itself must stay private. Slack supports DM;
                # Discord/Mattermost slash acknowledgments are ephemeral.
                if connection.provider in {"slack", "teams"} and not row.payload.get(
                    "private"
                ):
                    reply = "Send the linking code in a direct message to the bot."
                    crud_chat.transition(
                        db,
                        row,
                        "processing",
                        payload={**row.payload, "public_help": True},
                    )
                else:
                    identity = crud_chat.consume_code(
                        db,
                        connection,
                        row.external_user_id,
                        "",
                        digest=row.payload.get("link_digest")
                        or hashlib.sha256(
                            text.split(maxsplit=1)[1].strip().encode()
                        ).hexdigest(),
                    )
                    crud_chat.transition(
                        db,
                        row,
                        "processing",
                        user_id=identity.user_id,
                        payload={**row.payload, "actor_id": str(identity.user_id)},
                    )
                    if connection.provider == "teams":
                        crud_chat.remember_delivery_state(
                            db,
                            connection.id,
                            row.external_user_id,
                            {
                                "service_url": row.payload.get("service_url", ""),
                                "conversation_id": row.payload.get(
                                    "provider_conversation_id", ""
                                ),
                            },
                        )
                    reply = "Your Preloop user is linked. " + (
                        "Requests you can decide will arrive here."
                        if identity.approval_notifications
                        else "Turn on chat messages in Notifications to get requests here."
                    )
            else:
                user = crud_chat.principal(db, connection, row.external_user_id)
                if user is None:
                    if row.payload.get("actor_id"):
                        crud_chat.close_bindings(
                            db,
                            connection.id,
                            external_user_id=row.external_user_id,
                            owner_user_id=UUID(row.payload["actor_id"]),
                        )
                        crud_chat.transition(
                            db, row, "cancelled", last_error="Original actor revoked"
                        )
                        return True
                    # An unauthenticated actor may receive only this fixed help.
                    reply = "Link your identity from Preloop Settings → Chat connections, then use the provider-specific linking command shown there."
                    crud_chat.transition(
                        db,
                        row,
                        "processing",
                        payload={**row.payload, "public_help": True},
                    )
                else:
                    original_actor = row.payload.get("actor_id")
                    if original_actor and original_actor != str(user.id):
                        crud_chat.close_bindings(
                            db,
                            connection.id,
                            external_user_id=row.external_user_id,
                            owner_user_id=UUID(original_actor),
                        )
                        crud_chat.transition(
                            db, row, "cancelled", last_error="Identity was relinked"
                        )
                        return True
                    crud_chat.transition(
                        db,
                        row,
                        "processing",
                        user_id=user.id,
                        payload={**row.payload, "actor_id": str(user.id)},
                    )
                    broker = ChatBroker(db, connection, row.external_user_id, app)
                    if row.payload.get("approval_test"):
                        reply = (
                            "Test approval from Preloop. Private approval delivery is "
                            "working for this chat account. No decision is needed."
                        )
                    elif row.payload.get("conversation_watch"):
                        await broker.poll_conversation(row)
                        return True
                    elif row.payload.get("conversation_notice") or row.payload.get(
                        "policy_proposal"
                    ):
                        reply = text
                    elif row.payload.get("flow_watch"):
                        from preloop.services.chat_flows import watch_run

                        if not await watch_run(broker, row):
                            return True
                        reply = row.reply
                    elif row.payload.get("flow_notice"):
                        reply = text
                    elif (
                        not row.payload.get("approval_request_id")
                        and (
                            conversation_reply := await broker.conversation_command(row)
                        )
                        is not None
                    ):
                        reply = conversation_reply
                        crud_chat.transition(
                            db,
                            row,
                            "processing",
                            payload={**row.payload, "flow_conversation": True},
                        )
                    elif text.split(maxsplit=1)[0:1] in (["/ask"], ["/help"]):
                        from preloop.services.chat_flows import start_or_help

                        reply = await start_or_help(broker, row)
                        crud_chat.transition(
                            db,
                            row,
                            "processing",
                            payload={**row.payload, "flow_conversation": True},
                        )
                    elif row.payload.get("approval_request_id"):
                        request_id = UUID(row.payload["approval_request_id"])
                        crud_chat.transition(
                            db,
                            row,
                            "processing",
                            payload={
                                **row.payload,
                                "required_permissions": [
                                    "view_approvals",
                                    "decide_approvals",
                                ],
                                "resource_proofs": [
                                    {
                                        "kind": "approval_request",
                                        "id": str(request_id),
                                        "permission": "view_approvals",
                                    }
                                ],
                            },
                        )
                        approval_data = await broker.request(
                            "GET",
                            f"/api/v1/approval-requests/{request_id}",
                            "view_approvals",
                        )
                        approval_data["chat_recipient_context"] = row.payload.get(
                            "chat_recipient_context", ""
                        )
                        requester = None
                        if connection.provider == "mattermost":
                            from preloop.models.crud import crud_approval_request
                            from preloop.services import mattermost_approvals

                            card = mattermost_approvals.prepare(
                                db,
                                crud_approval_request.get(
                                    db, id=request_id, account_id=str(user.account_id)
                                ),
                                user,
                                recipients=row.payload.get(
                                    "chat_recipient_context", ""
                                ),
                            )
                            if card:
                                presentation["mattermost"] = card
                        if ", signed in as " in (
                            approval_data.get("managed_agent_name") or ""
                        ):
                            from preloop.models.crud import crud_approval_request
                            from preloop.services.approval_attribution import (
                                visible_requester,
                            )

                            request = crud_approval_request.get(
                                db, id=request_id, account_id=str(user.account_id)
                            )
                            if request:
                                if connection.provider == "slack":
                                    from preloop.services.slack_approvals import (
                                        slack_requester,
                                    )

                                    requester = slack_requester(db, request, user)
                                else:
                                    requester = visible_requester(db, request, user)
                        reply = _approval_prompt(
                            connection,
                            request_id,
                            approval_data,
                            requester=requester,
                            presentation=presentation,
                        )
                        if card := presentation.get("mattermost"):
                            reply = card["text"]
                    elif text.startswith("/"):
                        # Commit intent before the POST. A crash is observable.
                        permission = (
                            "decide_approvals"
                            if text.split()[0] in {"/approve", "/deny", "/answer"}
                            else "control_managed_agent"
                        )
                        crud_chat.transition(
                            db,
                            row,
                            "acting",
                            payload={**row.payload, "required_permission": permission},
                        )
                        parts = text.split(maxsplit=3)
                        resources = []
                        if parts[0] == "/note" and len(parts) >= 3:
                            resources.append(
                                {
                                    "kind": "runtime_session",
                                    "id": str(UUID(parts[1])),
                                    "permission": permission,
                                }
                            )
                        elif parts[0] == "/message" and len(parts) == 4:
                            resources.extend(
                                [
                                    {
                                        "kind": "managed_agent",
                                        "id": str(UUID(parts[1])),
                                        "permission": permission,
                                    },
                                    {
                                        "kind": "runtime_session",
                                        "id": str(UUID(parts[2])),
                                        "permission": permission,
                                    },
                                ]
                            )
                        elif (
                            parts[0] in {"/approve", "/deny", "/answer"}
                            and len(parts) >= 2
                        ):
                            resources.append(
                                {
                                    "kind": "approval_request",
                                    "id": str(UUID(parts[1])),
                                    "permission": permission,
                                }
                            )
                        crud_chat.transition(
                            db,
                            row,
                            "acting",
                            payload={**row.payload, "resource_proofs": resources},
                        )
                        reply = await asyncio.wait_for(
                            broker.command(text, str(row.id)), timeout=90
                        )
                    else:
                        reply = (
                            "Read-only account assistant: "
                            + await asyncio.wait_for(broker.answer(text), timeout=90)
                        )
                        crud_chat.transition(
                            db,
                            row,
                            "processing",
                            payload={
                                **row.payload,
                                "read_proofs": broker.read_proofs,
                                "read_windows": broker.read_windows,
                                "required_permission": "view_ai_models",
                            },
                        )
            crud_chat.transition(
                db,
                row,
                "reply_ready",
                reply=reply,
                payload={
                    **row.payload,
                    **({"approval_presentation": presentation} if presentation else {}),
                },
            )
        # Recheck revocation immediately before disclosing any stored response.
        if not row.payload.get("public_help"):
            actor_id = row.payload.get("actor_id")
            if not actor_id or row.user_id is None or str(row.user_id) != actor_id:
                crud_chat.transition(
                    db, row, "cancelled", last_error="Original actor is unavailable"
                )
                return True
        if row.user_id is not None:
            user = crud_chat.principal(db, connection, row.external_user_id)
            if user is None or user.id != row.user_id:
                crud_chat.close_bindings(
                    db,
                    connection.id,
                    external_user_id=row.external_user_id,
                    owner_user_id=row.user_id,
                )
                crud_chat.transition(
                    db, row, "cancelled", last_error="Identity revoked"
                )
                return True
            if row.payload.get("policy_proposal"):
                from preloop.services.policy_proposal_delivery import chat_due

                if not chat_due(db, row, user):
                    crud_chat.transition(
                        db, row, "cancelled", last_error="Proposal notice no longer due"
                    )
                    return True
            if row.payload.get("flow_notice") or row.run_execution_id:
                execution_id = row.payload.get("flow_notice") or str(
                    row.run_execution_id
                )
                await ChatBroker(db, connection, row.external_user_id, app).request(
                    "GET", f"/api/v1/flows/executions/{execution_id}", "view_flows"
                )
            if row.payload.get("conversation_id"):
                await ChatBroker(db, connection, row.external_user_id, app).request(
                    "GET",
                    f"/api/v1/flow-conversations/{row.payload['conversation_id']}",
                    "view_flows",
                )
            permission = row.payload.get("required_permission")
            if permission and not has_permission(user, permission, db):
                crud_chat.transition(
                    db, row, "cancelled", last_error="Permission revoked"
                )
                return True
            for required in row.payload.get("required_permissions", []):
                if not has_permission(user, required, db):
                    crud_chat.transition(
                        db, row, "cancelled", last_error="Permission revoked"
                    )
                    return True
            for resource in row.payload.get("resource_proofs", []):
                ChatBroker(
                    db, connection, row.external_user_id, app
                ).authorize_resource(
                    resource["kind"], resource["id"], resource["permission"]
                )
            if row.payload.get("read_proofs"):
                broker = ChatBroker(db, connection, row.external_user_id, app)
                broker.read_windows = row.payload.get("read_windows", {})
                await broker.validate_reads(row.payload["read_proofs"])
        if (
            connection.provider == "mattermost"
            and row.payload.get("transport") == "websocket"
        ):
            from preloop.services.mattermost_listener import verify_team_actor

            config = provider_config(connection)
            end_read_transaction(db)
            await verify_team_actor(config, row.external_user_id)
        delivery_state = {}
        if connection.provider == "teams":
            identity = crud_chat.identity(
                db, connection.id, external_user_id=row.external_user_id
            )
            stored = (identity.provider_state or {}) if identity else {}
            delivery_state = {
                "service_url": row.payload.get("service_url")
                or stored.get("service_url", ""),
                "conversation_id": row.payload.get("provider_conversation_id")
                or stored.get("conversation_id", ""),
            }
        address: dict[str, str] = {}
        presentation = row.payload.get("approval_presentation", {})
        if row.payload.get("personal_approval"):
            if not await _personal_approval_due(db, connection, row, app):
                return True
            from preloop.services.chat_content_delivery import private_presentation

            presentation = private_presentation(db, connection, row)
            delivery_state["receipt"] = address
        if card := presentation.get("card"):
            delivery_state["card"] = card
        if attachments := presentation.get("attachments"):
            delivery_state["attachments"] = attachments
        if card := presentation.get("mattermost"):
            from preloop.services.mattermost_approvals import live_attachments

            delivery_state["attachments"] = live_attachments(
                provider_config(connection), connection.id, row.id, card
            )
        crud_chat.transition(db, row, "sending")
        config = provider_config(connection)
        end_read_transaction(db)
        async with httpx.AsyncClient(
            trust_env=False, verify=ssl.create_default_context()
        ) as client:
            message_id = await send_private_reply(
                config,
                row.external_user_id,
                row.reply or "No answer available.",
                delivery_id=str(row.id),
                client=client,
                **delivery_state,
                **(
                    {
                        "channel_id": row.payload.get("channel_id") or "",
                        "thread_id": row.payload.get("thread_id") or "",
                    }
                    if connection.provider == "slack"
                    and not row.payload.get("private_account_answer")
                    and (
                        row.payload.get("flow_conversation")
                        or row.payload.get("flow_notice")
                    )
                    else {}
                ),
            )
        if row.payload.get("personal_approval"):
            from preloop.services.approval_service import audit_chat_approval_delivery

            request_id = UUID(row.payload["approval_request_id"])
            recipient_id = row.user_id
            provider = connection.provider
            account_id = connection.account_id
            _watch_approval(
                db,
                row,
                provider_message_id=message_id,
                payload={
                    **row.payload,
                    "delivery_address": address,
                    **(
                        {"content_version": presentation["content_version"]}
                        if "content_version" in presentation
                        else {}
                    ),
                    "delivered_at": datetime.utcnow().isoformat() + "Z",
                },
                last_error=None,
            )
            if message_id:
                from preloop.models.crud import crud_approval_request

                posted = crud_approval_request.get(
                    db, id=request_id, account_id=str(account_id)
                )
                if posted:
                    tool_name = posted.tool_name
                    end_read_transaction(db)
                    await audit_chat_approval_delivery(
                        request_id=request_id,
                        account_id=account_id,
                        tool_name=tool_name,
                        channel=f"{provider}-dm",
                        recipient_id=recipient_id,
                    )
        else:
            payload = row.payload
            if payload.get("approval_test"):
                payload = {
                    **payload,
                    "delivered_at": datetime.utcnow().isoformat() + "Z",
                }
            crud_chat.transition(
                db,
                row,
                "delivered",
                provider_message_id=message_id,
                payload=payload,
                last_error=None,
            )
    except ChatReadDeferredError:
        return True
    except ChatProviderRetryError as exc:
        crud_chat.transition(
            db,
            row,
            "failed" if row.attempts >= 3 else "pending",
            lease_until=None,
            next_attempt_at=datetime.utcnow() + timedelta(seconds=exc.retry_after),
            last_error=f"{connection.provider.title()} delivery rate limited",
        )
    except TeamsInstallRequiredError:
        crud_chat.transition(db, row, "failed", last_error=TEAMS_INSTALL_ERROR)
    except SlackCredentialError:
        logger.warning("Slack credential rejected for chat work %s", row.id)
        crud_chat.transition(
            db,
            row,
            "failed",
            last_error="Slack rejected the connection credential. Reconnect Slack.",
        )
    except HTTPException as exc:
        diagnostic = (
            f": {authentication_refusal_reason(exc.detail)}"
            if exc.status_code == 401
            else ""
        )
        logger.warning(
            "Chat work %s for %s failed (HTTP %d)%s",
            row.id,
            connection.provider,
            exc.status_code,
            diagnostic,
        )
        if (
            row.reply is not None
            and row.status in {"processing", "reply_ready"}
            and (exc.status_code == 429 or exc.status_code >= 500)
        ):
            defer_stored_response(db, row)
            return True
        crud_chat.transition(
            db,
            row,
            "failed",
            last_error=(
                LINKED_APPROVER_AUTH_ERROR
                if exc.status_code == 401 and row.payload.get("personal_approval")
                else f"Action denied or unavailable ({exc.status_code})"
            ),
        )
    except SlackDeliveryError as exc:
        crud_chat.transition(db, row, "failed", last_error=str(exc))
    except (ValueError, ChatProviderError):
        # Never store exception text that might include credentials/provider data.
        crud_chat.transition(
            db,
            row,
            "failed",
            last_error="Invalid request or provider refused operation",
        )
    except (httpx.HTTPError, asyncio.TimeoutError):
        if row.status in {"acting", "sending"}:
            crud_chat.transition(
                db,
                row,
                "uncertain",
                last_error="Operation outcome is uncertain; inspect before retrying",
            )
        elif row.reply is not None and row.status in {"processing", "reply_ready"}:
            defer_stored_response(db, row)
        else:
            crud_chat.transition(
                db,
                row,
                "failed" if row.attempts >= 3 else "pending",
                next_attempt_at=datetime.utcnow()
                + timedelta(seconds=30 * row.attempts),
                last_error="Service unavailable",
            )
    return True


def _other_recipients(labels: dict[UUID, str], viewer: UUID) -> str:
    """List up to five other distinct members selected for private delivery."""
    others = (label for member, label in labels.items() if member != viewer)
    names = list(islice(others, 6))
    if not names:
        return ""
    return (
        "Also asked: "
        + ", ".join(names[:5])
        + (" and others" if len(names) > 5 else "")
    )


def enqueue_approval_notifications(
    account_id: UUID,
    request_id: UUID,
    user_ids: list[UUID],
    *,
    destination: dict[str, Any] | None = None,
    include_workspace_approvers: bool = False,
    queued_recipients: set[UUID] | None = None,
    phase: str = "initial",
    kind: str = "approval",
    expires: datetime | None = None,
    rules: Any = None,
) -> int:
    """Hook called by existing approval notification service after recipients resolve."""
    from preloop.models.crud import notification_delivery as ledger
    from preloop.services.notification_dispatch import CHAT, Item, plan, queue_chat

    count = 0
    key = f"approval:{request_id}"
    now = datetime.utcnow()
    with get_session_factory()() as db:
        version = 0
        if expires is None:
            from preloop.models.crud import crud_approval_request

            current = crud_approval_request.get(
                db, id=request_id, account_id=str(account_id)
            )
            if current:
                version = current.arguments_version
                expires = current.expires_at
        item = Item(kind, "approval", expires)
        posted_in: dict[UUID, str] = {}
        workflow_dm_connection = None
        if destination:
            connection = crud_chat.connections.get(
                db, UUID(destination["connection_id"]), account_id=str(account_id)
            )
            if connection and connection.enabled and connection.provider == "slack":
                if channel := destination.get("channel_id"):
                    if channel_name := destination.get("channel_name"):
                        posted_in[connection.id] = (
                            "Also posted in #" + channel_name.lstrip("#")
                        )
                    try:
                        crud_chat.receive(
                            db,
                            connection=connection,
                            event_id=f"approval:{request_id}:channel",
                            external_user_id="",
                            payload={
                                "slack_approval": str(request_id),
                                "channel_id": channel,
                                "channel_name": destination.get("channel_name"),
                            },
                        )
                        count += 1
                    except Exception:
                        db.rollback()
                        logger.warning("Shared approval chat unavailable")
                if destination.get("dms"):
                    workflow_dm_connection = connection.id
        recipients = None if include_workspace_approvers else set(user_ids)
        identities = crud_chat.approval_identities(db, account_id, recipients)
        deliveries: list[tuple[models.ChatConnection, str, UUID, bool, datetime]] = []
        linked: set[tuple[UUID, str]] = set()
        labels: dict[UUID, str] = {}
        for identity, connection in identities:
            workflow_dm = connection.id == workflow_dm_connection
            linked.add((identity.user_id, connection.provider))
            action = plan(
                item,
                connection.provider,
                enabled=identity.approval_notifications,
                connected=True,
                stagger=False,
                now=now,
                rules=rules,
            )
            if action.due is None:
                if identity.user_id in user_ids:
                    ledger.schedule(
                        db,
                        account_id,
                        identity.user_id,
                        key,
                        kind,
                        f"{connection.provider}:{connection.id}",
                        None,
                        phase=phase,
                        reason=action.reason,
                    )
                continue
            user = crud_chat.principal(db, connection, identity.external_user_id)
            if (
                user is None
                or user.id != identity.user_id
                or not has_permission(user, "view_approvals", db)
                or not has_permission(user, "decide_approvals", db)
                or not crud_chat.eligible_approver(db, user, request_id)
            ):
                continue
            labels[user.id] = member_name(user)[:80]
            deliveries.append(
                (
                    connection,
                    identity.external_user_id,
                    user.id,
                    workflow_dm,
                    action.due,
                )
            )
        for uid in set(user_ids).union(labels):
            for provider in CHAT:
                if (uid, provider) not in linked:
                    ledger.schedule(
                        db,
                        account_id,
                        uid,
                        key,
                        kind,
                        provider,
                        None,
                        phase=phase,
                        reason="disconnected",
                    )
        db.commit()
        for connection, external_user_id, user_id, workflow_dm, due in deliveries:
            work = queue_chat(
                db,
                connection=connection,
                item=item,
                key=key,
                phase=phase,
                event_id=f"approval:{request_id}:{user_id}"
                + (f":{phase}" if phase != "initial" else ""),
                due=max(due, datetime.utcnow()),
                external_user_id=external_user_id,
                user_id=user_id,
                payload={
                    (
                        "slack_approval"
                        if connection.provider == "slack"
                        else "approval_request_id"
                    ): str(request_id),
                    "actor_id": str(user_id),
                    "personal_approval": True,
                    "delivery_version": version,
                    "workflow_dm": workflow_dm,
                    "chat_recipient_context": " · ".join(
                        filter(
                            None,
                            [
                                _other_recipients(labels, user_id),
                                posted_in.get(connection.id),
                            ],
                        )
                    ),
                },
            )
            if work is None:
                continue
            if queued_recipients is not None:
                queued_recipients.add(user_id)
            count += 1
    return count


async def probe_teams_credentials(
    db: Session,
    connection: models.ChatConnection,
    lease_token: str,
) -> bool:
    """Probe token acquisition and record only a fixed, secret-free health error."""
    from preloop.services.teams_auth import bot_token

    config = provider_config(connection)
    end_read_transaction(db)
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            await bot_token(config, client)
    except ChatProviderError:
        crud_chat.listener_health(
            db,
            connection.id,
            lease_token,
            "failed",
            last_error="Teams authentication failed; check credentials",
        )
        return False
    return True


async def run() -> None:
    """Initialize governance and NATS without API schedulers, then consume jobs."""
    from preloop.api.app import create_app

    # The gateway lifespan initializes all request-governance plugin hooks
    # fail-closed and connects NATS for Agent Control, but skips API workers.
    os.environ["PRELOOP_SERVICE_ROLE"] = "chat"
    app = create_app()
    from preloop.services.mattermost_listener import listen_connection
    import uuid

    token = str(uuid.uuid4())
    listeners: dict[UUID, asyncio.Task[None]] = {}
    stop = asyncio.Event()
    async with app.router.lifespan_context(app):
        while True:
            try:
                with get_session_factory()() as db:
                    connections = crud_chat.connections.get_multi(
                        db, enabled=True, limit=1000
                    )
                    for connection in connections:
                        if (
                            connection.provider == "mattermost"
                            and not provider_config(connection).verification_secret
                        ):
                            if (
                                connection.id not in listeners
                                or listeners[connection.id].done()
                            ):
                                listeners[connection.id] = asyncio.create_task(
                                    listen_connection(connection.id, stop)
                                )
                        elif crud_chat.claim_listener(db, connection.id, token):
                            if connection.provider == "slack":
                                from preloop.services.slack_oauth import (
                                    refresh_slack_connection,
                                )

                                if not await refresh_slack_connection(
                                    db, connection, token
                                ):
                                    continue
                            if (
                                connection.provider == "teams"
                                and not await probe_teams_credentials(
                                    db, connection, token
                                )
                            ):
                                continue
                            crud_chat.listener_health(
                                db,
                                connection.id,
                                token,
                                "worker_ready",
                                connected_at=datetime.utcnow(),
                                last_error=None,
                            )
                    worked = await process_one(db, app)
                if not worked:
                    await asyncio.sleep(2)
            except Exception:
                logger.error("Chat worker failed; durable state retained")
                await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(run())
