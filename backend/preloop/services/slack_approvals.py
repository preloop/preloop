"""Render Slack approvals and reconcile each delivered copy with its request."""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import celpy
import httpx
from fastapi import BackgroundTasks, HTTPException
from preloop.api.auth.permissions import has_permission
from preloop.config import settings
from preloop.models.db.session import end_read_transaction
from preloop.models import models
from preloop.models.schemas.approval_request import approval_question_context
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_approval_request,
    crud_chat,
)
from preloop.services.approval_outcome import approval_user_label
from preloop.services.cel_programs import compile_cel_program
from preloop.services.chat_assistant import ChatBroker
from preloop.services.chat_providers import (
    ChatProviderConfig,
    ChatProviderError,
    ChatProviderRetryError,
)
from preloop.services.chat_questions import question_lines
from preloop.services.chat_setup import provider_request
from preloop.services.external_approval import agent_visible_comment, uses_external_link
from preloop.services.mcp_catalog import amount_phrases
from preloop.utils.redaction import omit_preloop_markers, redact_dict
from sqlalchemy.orm import Session


def plain(value: str) -> dict[str, str]:
    """Render operator and agent text literally in Slack."""
    return {"type": "plain_text", "text": value}


def console_url(path: str) -> str:
    """Use the operator's canonical origin for links in Slack."""
    return str(settings.preloop_url).rstrip("/") + path


def _cel_path(node: celpy.Expression) -> tuple[str | int, ...] | None:
    """Read only statically named members and constant indexes rooted at args."""
    while node.data in {"member", "primary"}:
        node = node.children[0]
    if node.data == "ident" and str(node.children[0]) == "args":
        return ()
    if node.data not in {"member_dot", "member_index"}:
        return None
    parent, key = node.children
    prefix = _cel_path(parent)
    if prefix is None:
        return None
    if node.data == "member_dot":
        return (*prefix, str(key))
    while isinstance(key, celpy.Expression) and len(key.children) == 1:
        if key.data == "literal":
            try:
                index = ast.literal_eval(str(key.children[0]))
            except (ValueError, SyntaxError):
                return None
            if type(index) in (str, int):
                return (*prefix, index)
            return None
        if key.data not in {
            "expr",
            "conditionalor",
            "conditionaland",
            "relation",
            "addition",
            "multiplication",
            "unary",
            "member",
            "primary",
        }:
            return None
        key = key.children[0]
    return None


def _argument_paths(context: dict[str, Any]) -> list[tuple[str | int, ...]]:
    """Extract argument operands without treating quoted text as a field name."""
    expression = str(context.get("expression") or "").strip()
    if not expression:
        return []
    if context.get("expression_type") != "cel":
        # Simple rules compare one dotted field to a literal on the right.
        match = re.match(
            r"^(?:args\.)?(\w+(?:\.\w+)*?)(?=\s*(?:[!=<>]|\.(?:contains|matches)\s*\())",
            expression,
        )
        return [tuple(match[1].split("."))] if match else []
    try:
        tree = compile_cel_program(expression).ast
        paths = dict.fromkeys(
            path for member in tree.find_data("member") if (path := _cel_path(member))
        )
    except (celpy.CELParseError, RecursionError):
        return []
    prefixes = {path[:-1] for path in paths}
    return [path for path in paths if path not in prefixes]


def approval_message(
    request: models.ApprovalRequest,
    receipt: UUID,
    deciders: list[str],
    *,
    frozen: bool = False,
    recipient_voted: bool = False,
    api_key_name: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Build bounded, non-mentioning blocks from the stored rule and votes."""
    status = request.status
    if (
        not frozen
        and status == "pending"
        and getattr(request, "timeout_decision", None) != "approve"
        and request.expires_at
        and request.expires_at <= datetime.utcnow()
    ):
        status = "expired"
    workflow = request.approval_workflow
    active = (
        status == "pending"
        and not uses_external_link(workflow)
        and not recipient_voted
        and (
            frozen
            or request.expires_at is None
            or request.expires_at > datetime.utcnow()
        )
    )
    context = request.rule_context or {}
    args = omit_preloop_markers(redact_dict(request.tool_args or {}))
    caller = (
        f"API key: {api_key_name}"
        if api_key_name and not request.managed_agent_name
        else f"Agent: {request.managed_agent_name or 'Unidentified agent'}"
    )
    lines = [caller, f"Tool: {request.tool_name}"]
    question = approval_question_context(request.tool_name, args)
    if question["is_question"] and not uses_external_link(workflow):
        prompt, can_answer = question_lines(question)
        lines.extend(prompt)
    else:
        can_answer = False
    for field in ("rule_name", "explanation"):
        if context.get(field):
            lines.append(str(context[field])[:500])
    money = dict(amount_phrases(request.tool_name, args))
    lines.extend(money.values())
    for parts in _argument_paths(context):
        value = args
        path = ""
        for part in parts:
            if isinstance(part, int):
                path += f"[{part}]"
                value = (
                    value[part]
                    if isinstance(value, list) and 0 <= part < len(value)
                    else None
                )
            else:
                path += ("." if path else "") + part
                value = value.get(part) if isinstance(value, dict) else None
        if path in money:
            continue
        if isinstance(value, (dict, list)):
            # An object reference can contain unrelated confidential arguments.
            display = "(see details in Preloop)"
        else:
            display = json.dumps(value, ensure_ascii=False)[:220]
        lines.append(f"{path}: {display}")
    votes = request.responses or []
    required = workflow.approvals_required or 1
    progress = sum(v.get("decision") == "approved" for v in votes)
    timed_out = getattr(request, "auto_approved_reason", None) == "timeout"
    final = ["Automatically approved at timeout" if timed_out else status.capitalize()]
    if status == "pending" and recipient_voted:
        final.append("Your response was recorded")
    if status == "pending" and required > 1:
        final.append(f"{progress} of {required} approved")
    if deciders and not timed_out:
        final.append(", ".join(deciders)[:500])
    timing = []
    timestamp = request.expires_at if status == "pending" else request.resolved_at
    if status == "expired" and timestamp is None:
        timestamp = request.expires_at
    if status == "pending" and not frozen:
        notice = getattr(request, "timeout_approval_notice", None)
        if isinstance(notice, str):
            lines.append(notice)
    if frozen and status == "pending":
        final.append("Deadline paused")
    elif timestamp:
        utc = timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).astimezone(
            timezone.utc
        )
        epoch = int(utc.timestamp())
        fallback = f"{utc:%Y-%m-%d %H:%M UTC}"
        if status == "pending":
            label = "Expires "
            when = " ({ago})"
        else:
            label = ""
            when = ""
        # Only server-generated timestamps use Slack markup.
        timing.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"{label}<!date^{epoch}^{{date_short_pretty}} at {{time}}{when}|{fallback}>",
                    }
                ],
            }
        )
    summary = " · ".join(final)
    if status == "declined" and context.get("source") != "upstream_scope_refusal":
        comment = agent_visible_comment(request)
        if isinstance(comment, str) and comment.strip():
            summary += f"\nReason: {comment.strip()[:500]}"
    actions = []
    if active:
        if question["is_question"]:
            actions = ([("answer", "Answer")] if can_answer else []) + [
                ("decline", "Dismiss")
            ]
        elif question["question_schema"]:
            actions = [("decline", "Decline")]
        else:
            actions = [("approve", "Approve"), ("decline", "Decline")]
    buttons = [
        {
            "type": "button",
            "action_id": action,
            "text": plain(label),
            "value": str(receipt),
        }
        for action, label in actions
    ]
    buttons.append(
        {
            "type": "button",
            "action_id": "open",
            "text": plain("Open in Preloop"),
            "url": console_url(f"/console/approval/{request.id}"),
        }
    )
    return {
        "text": f"{request.tool_name}: {summary}",
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        "blocks": [
            {"type": "section", "text": plain("\n".join(lines)[:2900])},
            {"type": "section", "text": plain(summary)},
            *timing,
            {"type": "actions", "elements": buttons},
        ],
    }, status == "pending"


def decline_modal(receipt: str) -> dict[str, Any]:
    """Keep the original delivery reference in Slack's signed modal state."""
    return {
        "type": "modal",
        "callback_id": "decline",
        "private_metadata": receipt,
        "title": plain("Decline request"),
        "submit": plain("Decline"),
        "close": plain("Cancel"),
        "blocks": [
            {
                "type": "input",
                "block_id": "reason",
                "label": plain("Reason"),
                "optional": True,
                "element": {
                    "type": "plain_text_input",
                    "action_id": "reason",
                    "multiline": True,
                    "max_length": 1000,
                },
            }
        ],
    }


def answer_modal(receipt: str) -> dict[str, Any]:
    """Collect a numbered choice or a free-text answer in Slack."""
    view = decline_modal(receipt)
    view.update(
        callback_id="answer",
        title=plain("Answer question"),
        submit=plain("Send answer"),
    )
    field = view["blocks"][0]
    field.update(block_id="answer", label=plain("Answer"), optional=False)
    field["element"]["action_id"] = "answer"
    return view


async def slack_post(
    config: ChatProviderConfig, method: str, **payload: Any
) -> dict[str, Any]:
    """Call a fixed Slack Web API method using the connection's encrypted credentials."""
    return await provider_request(
        config, "POST", "/" + method, payload=payload, delivery=True
    )


async def _interaction_response(
    config: ChatProviderConfig, method: str, **payload: Any
) -> None:
    """Exchange the short-lived trigger immediately after acknowledging Slack."""
    try:
        await slack_post(config, method, **payload)
    except (ChatProviderError, httpx.HTTPError, TimeoutError) as exc:
        logging.getLogger(__name__).warning(
            "Slack %s failed (%s)", method, type(exc).__name__
        )


async def deliver_approval(
    db: Session,
    connection: models.ChatConnection,
    config: ChatProviderConfig,
    row: models.ChatWork,
    app: Any,
) -> None:
    """Post once, then periodically update this copy until the request resolves."""
    account = crud_account.get(db, id=connection.account_id)
    if not account or not account.is_active:
        crud_chat.transition(db, row, "cancelled", last_error="Account unavailable")
        return
    payload = dict(row.payload)
    request_id = UUID(payload["slack_approval"])
    request = crud_approval_request.get(
        db, id=request_id, account_id=str(connection.account_id)
    )
    if not request:
        crud_chat.transition(
            db, row, "cancelled", last_error="Approval request unavailable"
        )
        return
    if payload.get("actor_id"):
        actor = crud_chat.principal(db, connection, row.external_user_id)
        if (
            actor is None
            or str(actor.id) != payload["actor_id"]
            or not has_permission(actor, "decide_approvals", db)
            or (
                request.status == "pending"
                and not crud_chat.eligible_approver(db, actor, request_id)
            )
        ):
            crud_chat.transition(
                db, row, "cancelled", last_error="Approver no longer eligible"
            )
            return
        broker = ChatBroker(db, connection, row.external_user_id, app)
        broker.authorize_resource("approval_request", str(request_id), "view_approvals")
        if not row.provider_message_id:
            await broker.request(
                "GET", f"/api/v1/approval-requests/{request_id}", "view_approvals"
            )
    names = []
    for vote in (request.responses or [])[-10:]:
        decision = vote.get("decision")
        if request.status == "pending" or decision == request.status:
            name = approval_user_label(
                db, str(connection.account_id), vote.get("user_id")
            )
            names.append(
                f"{name} ({decision})" if request.status == "pending" else name
            )
    names = list(dict.fromkeys(names))
    if request.status in ("approved", "declined") and not names:
        if request.decided_by_ai:
            names.append("AI review")
        elif request.auto_approved_reason:
            names.append("policy")

    from preloop.models.crud import crud_account_halt

    frozen = bool(
        request.status == "pending"
        and request.expires_at
        and request.expires_at <= datetime.utcnow()
        and crud_account_halt.approval_frozen(
            db, request.account_id, request.expires_at
        )
    )
    recipient_voted = bool(
        payload.get("actor_id")
        and any(
            str(vote.get("user_id")) == payload["actor_id"]
            for vote in request.responses or []
        )
    )
    api_key = (
        crud_api_key.get(db, id=request.api_key_id, account_id=str(request.account_id))
        if request.api_key_id and not request.managed_agent_name
        else None
    )
    message, pending = approval_message(
        request,
        row.id,
        names,
        frozen=frozen,
        recipient_voted=recipient_voted,
        api_key_name=api_key.name if api_key else None,
    )
    digest = hashlib.sha256(json.dumps(message).encode()).hexdigest()
    ts = row.provider_message_id
    first_delivery = not ts
    if digest != payload.get("digest"):
        end_read_transaction(db)
        if not payload.get("channel_id"):
            dm = await slack_post(
                config, "conversations.open", users=row.external_user_id
            )
            payload["channel_id"] = dm["channel"]["id"]
        channel = payload["channel_id"]
        if ts:
            try:
                await slack_post(
                    config,
                    "chat.update",
                    channel=channel,
                    ts=ts,
                    text=message["text"],
                    blocks=message["blocks"],
                    parse="none",
                )
            except ChatProviderRetryError:
                raise
            except ChatProviderError:
                if pending or not payload.get("personal_approval"):
                    raise
                crud_chat.transition(db, row, "sending")
                end_read_transaction(db)
                await slack_post(
                    config,
                    "chat.postMessage",
                    channel=channel,
                    text=f"Preloop approval {request_id} is closed. {message['text']}",
                    mrkdwn=False,
                )
        else:
            crud_chat.transition(db, row, "sending")
            end_read_transaction(db)
            sent = await slack_post(
                config,
                "chat.postMessage",
                channel=channel,
                client_msg_id=str(row.id),
                **message,
            )
            ts = sent["ts"]
            if payload.get("personal_approval"):
                payload["delivered_at"] = datetime.utcnow().isoformat() + "Z"
        payload["digest"] = digest
    recipient_id = row.user_id
    account_id = request.account_id
    tool_name = request.tool_name
    crud_chat.transition(
        db,
        row,
        "pending" if pending else "delivered",
        attempts=0,
        lease_until=None,
        provider_message_id=ts,
        payload=payload,
        last_error=None,
        next_attempt_at=datetime.utcnow() + timedelta(seconds=10),
    )
    if first_delivery and ts:
        end_read_transaction(db)
        from preloop.services.approval_service import audit_chat_approval_delivery

        await audit_chat_approval_delivery(
            request_id=request_id,
            account_id=account_id,
            tool_name=tool_name,
            channel="slack-dm" if recipient_id else "slack-channel",
            recipient_id=recipient_id,
        )


def handle_interaction(
    db: Session,
    connection: models.ChatConnection,
    config: ChatProviderConfig,
    interaction: dict[str, Any],
    background: BackgroundTasks,
) -> dict[str, Any]:
    """Bind the Slack message to its stored receipt before scheduling a decision."""
    try:
        user_id = interaction["user"]["id"]
        submission = interaction["type"] == "view_submission"
        answer = None
        if submission:
            view = interaction["view"]
            action = view["callback_id"]
            receipt = UUID(view["private_metadata"])
            values = view["state"]["values"]
            if action == "answer":
                answer = values["answer"]["answer"]["value"]
                if not isinstance(answer, str) or not 1 <= len(answer) <= 1000:
                    raise ValueError()
                reason = ""
            elif action == "decline":
                reason = values["reason"]["reason"]["value"] or ""
            else:
                raise ValueError()
            event = view["id"]
        else:
            (button,) = interaction["actions"]
            action = button["action_id"]
            if action == "open":
                return {}
            if action not in {"approve", "decline", "answer"}:
                raise ValueError()
            receipt = UUID(button["value"])
            event = interaction["trigger_id"]
            reason = ""
        if not all(isinstance(v, str) and 0 < len(v) <= 512 for v in (event, user_id)):
            raise ValueError()
        if not isinstance(reason, str) or len(reason) > 1000:
            raise ValueError()
        row = crud_chat.work.get(db, id=receipt, account_id=str(connection.account_id))
        if (
            not row
            or row.connection_id != connection.id
            or not row.payload.get("slack_approval")
        ):
            raise ValueError()
        channel = row.payload["channel_id"]
        if not submission and (
            interaction["container"]["channel_id"] != channel
            or interaction["container"]["message_ts"] != row.provider_message_id
        ):
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ChatProviderError("Invalid Slack action") from exc
    actor = crud_chat.principal(db, connection, user_id)
    request_id = UUID(row.payload["slack_approval"])
    if actor is None:
        proof = crud_chat.offer_slack_link(db, connection, user_id)
        link = console_url(
            f"/console/settings/chat#slack-link={connection.id}.{user_id}.{proof}"
        )
        background.add_task(
            _interaction_response,
            config,
            "chat.postEphemeral",
            channel=channel,
            user=user_id,
            text=f"<{link}|Link your Preloop account> and click the button again.",
        )
    elif not crud_chat.eligible_approver(db, actor, request_id) or not has_permission(
        actor, "decide_approvals", db
    ):
        background.add_task(
            _interaction_response,
            config,
            "chat.postEphemeral",
            channel=channel,
            user=user_id,
            text="This request is closed or you are not an eligible approver.",
        )
    elif not submission and action in {"decline", "answer"}:
        background.add_task(
            _interaction_response,
            config,
            "views.open",
            trigger_id=event,
            view=(answer_modal if action == "answer" else decline_modal)(str(receipt)),
        )
    else:
        crud_chat.receive(
            db,
            connection=connection,
            external_user_id=user_id,
            event_id="slack-action:" + hashlib.sha256(event.encode()).hexdigest(),
            payload={
                "slack_decision": str(request_id),
                "approved": action == "approve",
                "comment": reason,
                "answer": answer,
                "actor_id": str(actor.id),
                "channel_id": channel,
            },
        )
    return {}


async def decide(
    db: Session,
    connection: models.ChatConnection,
    config: ChatProviderConfig,
    row: models.ChatWork,
    app: Any,
) -> None:
    """Use the console endpoint with the live linked identity and all route dependencies."""
    actor = crud_chat.principal(db, connection, row.external_user_id)
    if not actor or str(actor.id) != row.payload["actor_id"]:
        crud_chat.transition(db, row, "cancelled", last_error="Linked identity changed")
        return
    request_id = UUID(row.payload["slack_decision"])
    crud_chat.transition(db, row, "acting")
    try:
        broker = ChatBroker(db, connection, row.external_user_id, app)
        if row.payload.get("answer") is not None:
            await broker.answer_question(request_id, row.payload["answer"])
        else:
            await broker.request(
                "POST",
                f"/api/v1/approval-requests/{request_id}/decide",
                "decide_approvals",
                {
                    "approved": row.payload["approved"],
                    "comment": row.payload["comment"],
                },
            )
    except HTTPException as exc:
        end_read_transaction(db)
        await slack_post(
            config,
            "chat.postEphemeral",
            user=row.external_user_id,
            channel=row.payload["channel_id"],
            text=(
                exc.detail
                if row.payload.get("answer") is not None
                and exc.status_code == 422
                and isinstance(exc.detail, str)
                else "Preloop declined this action. Open the request in Preloop to review its status and permissions."
            ),
        )
        raise
    crud_chat.transition(db, row, "delivered")
