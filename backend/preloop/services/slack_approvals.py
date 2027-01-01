"""Render Slack approvals and reconcile each delivered copy with its request."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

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
from preloop.services.approval_edit import edits_of
from preloop.services.approval_service import requires_reason
from preloop.services.approval_outcome import approval_user_label
from preloop.services.approval_review import (
    Excerpt,
    can_receive_original,
    held_excerpt,
    note_fields,
    pending_original,
    policy_review,
)
from preloop.services.chat_approval_context import (
    BATCH_LABEL,
    CHANGED_LABEL,
    CONTENT_PREVIEW,
    content_allowed,
    content_settings,
    approval_context_for_request,
    recorded_member,
    shorten,
    approval_arguments,
    call_title,
    formatted_argument,
    rule_reason,
)
from preloop.services.approval_attribution import visible_requester
from preloop.services.chat_assistant import ChatBroker
from preloop.services.chat_providers import (
    ChatProviderConfig,
    ChatProviderError,
    ChatProviderRetryError,
)
from preloop.services.chat_questions import question_lines
from preloop.services.chat_setup import provider_request
from preloop.services.external_approval import agent_visible_comment, uses_external_link
from preloop.utils.approval_closure import (
    SESSION_ENDED,
    closed_by,
    closed_reason,
    is_dismissed,
)
from preloop.utils.redaction import omit_preloop_markers, redact_dict
from sqlalchemy.orm import Session


def plain(value: str) -> dict[str, str]:
    """Render operator and agent text literally in Slack."""
    return {"type": "plain_text", "text": value}


def console_url(path: str) -> str:
    """Use the operator's canonical origin for links in Slack."""
    return str(settings.preloop_url).rstrip("/") + path


def excerpt_block(excerpt: Excerpt) -> dict[str, Any]:
    """Highlight the flagged span without interpreting content as Slack markup."""
    elements = [
        {"type": "text", "text": text, **style}
        for text, style in (
            (excerpt.before, {}),
            (excerpt.flagged, {"style": {"bold": True}}),
            (excerpt.after, {}),
        )
        if text
    ]
    return {
        "type": "rich_text",
        "elements": [{"type": "rich_text_section", "elements": elements}],
    }


def ordinary_call(request: models.ApprovalRequest) -> bool:
    """Keep specialized questions, external workflows and reviews unchanged."""
    if (request.rule_context or {}).get("connection_note_review") is True:
        return not uses_external_link(request.approval_workflow)
    question = approval_question_context(
        request.tool_name, request.tool_args or {}, request.rule_context
    )
    return not (
        question["is_question"]
        or question["question_schema"]
        or (request.rule_context or {}).get("runner_flow")
        or policy_review(request)
        or uses_external_link(request.approval_workflow)
    )


def slack_requester(
    db: Session, request: models.ApprovalRequest, actor: models.User | None
) -> str | None:
    """Keep the recorded Slack label without publishing a profile lookup.

    Channels receive only the stored suffix. For a DM, apply the existing
    visibility check even when OAuth supplied no separately resolvable owner.
    """
    from preloop.services.member_scope import own_work_user_id

    recorded = recorded_member(request.managed_agent_name)
    if actor is None:
        return recorded
    if recorded and own_work_user_id(db, actor) is None:
        return recorded
    return visible_requester(db, request, actor)


def _shown_ref(receipt: UUID | str, request: models.ApprovalRequest) -> str:
    """The delivery, and which version of the arguments it shows."""
    version = len(edits_of(request))
    return f"{receipt}.{version}" if version else str(receipt)


def _read_ref(value: str) -> tuple[UUID, int]:
    """Split a reference of :func:`_shown_ref`.

    Raises:
        ValueError: It is not one.
    """
    receipt, separator, version = value.partition(".")
    if separator and not (version.isascii() and version.isdigit()):
        raise ValueError("Invalid reference")
    return UUID(receipt), int(version or 0)


def _text_size(item: Any) -> int:
    """Count UTF-16 units across nested rich text, fields and context blocks."""
    if isinstance(item, list):
        return sum(_text_size(child) for child in item)
    if isinstance(item, dict):
        return sum(_text_size(item.get(key)) for key in ("text", "elements", "fields"))
    return len(item.encode("utf-16-le")) // 2 if isinstance(item, str) else 0


def _detail(
    blocks: list[dict[str, Any]],
    label: str,
    value: str,
    *,
    code: bool = False,
    content: bool = False,
) -> None:
    """Style literal text without passing any of it through Slack markup."""
    elements = []
    for text, bold in ((label, True), (value, False)):
        while text and len(blocks) <= 90:
            # Stay under 2,000 units even for preformatted text and emoji.
            piece = text[:1900]
            if _text_size(piece) > 1900:
                piece = piece[:950]
            if content and not bold and len(text) > len(piece):
                # Prefer complete lines when splitting a long message or code.
                newline = piece.rfind("\n", len(piece) // 2)
                if newline >= 0:
                    piece = piece[: newline + 1]
            text = text[len(piece) :]
            element: dict[str, Any] = {"type": "text", "text": piece}
            if bold:
                element["style"] = {"bold": True}
            elements.append(
                {
                    "type": "rich_text_preformatted"
                    if code and not bold
                    else "rich_text_section",
                    "elements": [element],
                }
            )
            if text or not bold or not value:
                blocks.append({"type": "rich_text", "elements": elements})
                elements = []


def _metadata(blocks: list[dict[str, Any]], label: str, value: str) -> None:
    """Pair a constant label with literal small print."""
    if value:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": f"*{label}*"},
                    plain(shorten(value, 2900)),
                ],
            }
        )


def call_blocks(
    request: models.ApprovalRequest,
    api_key_name: str | None,
    requester: str | None,
    *,
    full: bool = False,
    show_content: bool = False,
) -> tuple[list[dict[str, Any]], str, str, str, bool]:
    """Render the same permitted facts in the message and review form."""
    headline, rows = approval_context_for_request(
        request, api_key_name=api_key_name, requester=requester, slack=True
    )
    facts = dict(rows)
    # The stored client label already identifies the signed-in member.
    # Only a separate, authorized requester may add another name.
    agent = facts.get("Agent") or "API key " + facts.get("API key", "")
    if requester and (
        agent == requester or ", signed in as " in facts.get("Agent", "")
    ):
        requester = None
    who = "Asked by " + (" · ".join(filter(None, [requester, agent])))
    tool = facts.get("Tool", "")
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": plain(shorten(headline, 150))}
    ]

    def section(text: str) -> None:
        if not full:
            text = shorten(text, 2900)
        while text and len(blocks) <= 90:
            piece = text[:2900]
            if len(piece.encode("utf-16-le")) > 5800:
                piece = piece[:1450]
            blocks.append({"type": "section", "text": plain(piece)})
            text = text[len(piece) :]

    if (request.rule_context or {}).get("connection_note_review") is True:
        who = "Asked by " + (
            requester or request.managed_agent_name or api_key_name or "an agent"
        )
        section(who)
        if not full:
            section("Summary. Open the full request to compare both notes.")
        for label, value in note_fields(request.tool_args or {}, full=full):
            section(f"{label}\n{value}")
        return (
            blocks,
            headline,
            who,
            "Preloop applies the note on approval, even if the agent disconnects.",
            True,
        )

    headline = call_title(tool)
    blocks[0]["text"] = plain(shorten(headline, 150))
    blocks.append({"type": "context", "elements": [plain(shorten(who, 2000))]})
    for label in ("Agent reason", BATCH_LABEL, CHANGED_LABEL):
        if facts.get(label):
            _detail(blocks, label, facts[label])
    args = approval_arguments(request, show_content=show_content)
    review = len(args) > 8 or any(a.withheld or a.shortened for a in args)
    for arg in args if full else args[:8]:
        if arg.withheld and not arg.value and not full:
            continue
        label = (arg.name if full else shorten(arg.name, 300)) or "Argument"
        if arg.content and label != arg.name:
            review = True
        if arg.compared:
            label += " · compared by the rule"
        value, code = formatted_argument(arg)
        if arg.withheld and not value:
            value = "Not shown in Slack. Open case to read it."
        elif arg.withheld:
            value += " · Content not shown in Slack. Open case to read it."
        if "hidden, open in Preloop" in value:
            review = True
        limit = CONTENT_PREVIEW if arg.content else 300
        if not full and _text_size(value) > limit:
            review = True
            value = f"{shorten(value, limit + 1)} ({len(value):,} characters)"
        # Section fields support two columns but no rich text. Only simple
        # words and numbers can enter markup. Everything else stays literal.
        if (
            not code
            and len(arg.name) <= 30
            and len(value) <= 40
            and re.fullmatch(r"[a-zA-Z0-9 -]+", arg.name)
            and re.fullmatch(r"[a-zA-Z0-9 -]+", value)
        ):
            if "fields" not in blocks[-1] or len(blocks[-1]["fields"]) == 10:
                blocks.append({"type": "section", "fields": []})
            blocks[-1]["fields"].append(
                {"type": "mrkdwn", "verbatim": True, "text": f"*{label}*\n{value}"}
            )
        else:
            _detail(blocks, label, value or '""', code=code, content=arg.content)
        if len(blocks) > 90:
            break
    if not full:
        if len(args) > 8:
            section(f"{len(args) - 8} more arguments.")
        hidden = [a.name for a in args if a.withheld]
        if hidden:
            section("Arguments not shown in Slack: " + ", ".join(hidden))
    for label in ("Statements", "Requests"):
        if facts.get(label):
            _detail(blocks, label, facts[label], code=True)
    context = request.rule_context or {}
    why = rule_reason(context)
    if why and not context.get("explanation"):
        compared = ", ".join(
            f"{a.name} is {a.value}"
            for a in args
            if a.compared
            and not a.withheld
            and len(a.value) <= 40
            and not formatted_argument(a)[1]
        )
        if compared:
            why = f"{why} matched: {compared}."
    for label in ("Tool", "Server", "Rule"):
        _metadata(blocks, label, facts.get(label, ""))
    _metadata(blocks, "Why", why)
    if full and request.expires_at:
        _metadata(blocks, "Deadline", f"{request.expires_at:%Y-%m-%d %H:%M} UTC")
    consequence = "Approving allows this call once. Denying prevents it."
    return blocks, headline, who, consequence, review


def _reason_input(*, required: bool) -> dict[str, Any]:
    """Collect a decision comment in the signed Slack view."""
    return {
        "type": "input",
        "block_id": "reason",
        "label": plain("Reason"),
        "optional": not required,
        "element": {
            "type": "plain_text_input",
            "action_id": "reason",
            "multiline": True,
            "max_length": 1000,
        },
    }


def review_modal(
    request: models.ApprovalRequest,
    receipt: str,
    api_key_name: str | None,
    requester: str | None,
    *,
    show_content: bool = False,
) -> dict[str, Any]:
    """Allow submission only when all permitted arguments fit Slack's modal."""
    blocks, _, _, consequence, _ = call_blocks(
        request, api_key_name, requester, full=True, show_content=show_content
    )
    blocks.append({"type": "section", "text": plain(consequence)})
    modal: dict[str, Any] = {
        "type": "modal",
        "callback_id": "approve",
        "private_metadata": receipt,
        "title": plain("Approve request"),
        "close": plain("Cancel"),
        "blocks": [],
    }
    # Reserve room for modal controls and the overflow link on expanded views.
    remaining = 40000 - (200 if show_content else 0)
    for i, block in enumerate(blocks):
        size = _text_size(block)
        if i >= 90 or size > remaining:
            if i >= 90 or remaining < 200:
                modal["blocks"].pop()
            url = console_url(f"/console/approval/{request.id}")
            modal["blocks"].append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"The rest is too long for Slack. <{url}|Open case to decide>.",
                    },
                }
            )
            return modal
        remaining -= size
        modal["blocks"].append(block)
    if requires_reason(request):
        modal["blocks"].append(_reason_input(required=True))
    modal["submit"] = plain("Approve")
    return modal


def approval_message(
    request: models.ApprovalRequest,
    receipt: UUID,
    deciders: list[str],
    *,
    asked: str = "",
    frozen: bool = False,
    requester: str | None = None,
    pressed: str = "",
    recipient_voted: bool = False,
    linked: bool = True,
    show_content: bool = False,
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
    headline, rows = approval_context_for_request(
        request, api_key_name=api_key_name, requester=requester, slack=True
    )
    question = approval_question_context(
        request.tool_name, redact_dict(request.tool_args or {}), context
    )
    can_answer = False
    interactive_question = question["is_question"] and not uses_external_link(workflow)
    contextual = context.get("source") in {
        "model_io_rule",
        "sensitive_data_rule",
    } or not (
        question["is_question"]
        or question["question_schema"]
        or uses_external_link(workflow)
    )
    if interactive_question:
        rows = (
            [
                (label, value)
                for label, value in rows
                if label
                in {"Agent", "API key", "Tool", "Server", "Rule", "Explanation"}
            ]
            if not context.get("runner_flow")
            else rows
        )
    lines = [f"{label}: {value}" for label, value in rows]
    if interactive_question:
        prompt, can_answer = question_lines(question)
        after_tool = next(
            (index + 1 for index, (label, _) in enumerate(rows) if label == "Tool"),
            len(rows),
        )
        lines[after_tool:after_tool] = prompt
    elif contextual:
        lines.insert(0, headline)
    votes = request.responses or []
    required = workflow.approvals_required or 1
    progress = sum(v.get("decision") == "approved" for v in votes)
    automatic = getattr(request, "auto_approved_reason", None)
    timed_out = automatic in ("timeout", "question_default")
    final = [
        "Automatically approved at timeout"
        if automatic == "timeout"
        else "No answer, default applied"
        if automatic == "question_default"
        else status.capitalize()
    ]
    if is_dismissed(request):
        final = ["Dismissed"]
    elif closed_reason(request) == SESSION_ENDED:
        final.append("The session that asked has ended")
    if status == "pending" and recipient_voted:
        final.append("Your response was recorded")
    if status == "pending" and required > 1:
        final.append(f"{progress} of {required} approved")
    if deciders and not timed_out:
        if status in {"approved", "declined"} or is_dismissed(request):
            final[0] += " by " + ", ".join(deciders)[:500]
        else:
            final.append(", ".join(deciders)[:500])
    timing = [plain(shorten(asked, 2000))] if asked else []
    deadline_text = ""
    notice = None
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
        deadline_text = f"{label}{fallback}"
        # Only server-generated timestamps use Slack markup.
        timing.append(
            {
                "type": "mrkdwn",
                "text": f"{label}<!date^{epoch}^{{date_short_pretty}} at {{time}}{when}|{fallback}>",
            }
        )
    if status in {"approved", "declined"}:
        from preloop.services.continuation import chat_result

        if delivery := chat_result(request):
            final.append(delivery)
    summary = " · ".join(final)
    if status == "declined" and context.get("source") != "upstream_scope_refusal":
        comment = agent_visible_comment(request)
        if isinstance(comment, str) and comment.strip():
            summary += f"\nReason: {comment.strip()[:500]}"
    actions = []
    note = context.get("connection_note_review") is True
    if note and not linked:
        active = False
    if note and status == "approved" and request.execution_notice:
        summary += " · " + request.execution_notice
    if active:
        if question["is_question"]:
            actions = ([("answer", "Answer")] if can_answer else []) + [
                ("decline", "Decline to answer")
            ]
        elif question["question_schema"]:
            actions = [("decline", "Decline")]
        else:
            actions = [("approve", "Approve"), ("decline", "Decline")]
    buttons: list[dict[str, Any]] = [
        {
            "type": "button",
            "action_id": action,
            "text": plain(label),
            "value": _shown_ref(receipt, request),
            "style": "danger" if action == "decline" else "primary",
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
    ordinary = ordinary_call(request) and (not note or linked)
    # Said without a time: the message is not edited again after the call ran.
    on_poll = ordinary and getattr(request, "awaiting_poll", None) is True
    runs_later = "The call runs when the agent asks again."
    if not ordinary and requires_reason(request):
        buttons = [button for button in buttons if button["action_id"] != "approve"]
    if ordinary:
        blocks, headline, who, consequence, review = call_blocks(
            request, api_key_name, requester, show_content=show_content
        )
        buttons[-1]["text"] = plain("Open case")
        if active and note:
            buttons[0]["action_id"] = "review"
        elif active:
            buttons[1]["text"] = plain("Deny")
            if review:
                buttons[0].update(action_id="review", text=plain("Review and approve"))
                consequence = "Some values are shortened or not shown. Review them in full before approving."
        if status == "pending" and not frozen:
            timing.append(plain(notice or "If nobody answers, the call is refused."))
            if on_poll and not notice:
                timing.append(plain(runs_later))
    elif contextual:
        blocks = [{"type": "header", "text": plain(shorten(headline, 150))}]
        if shorten(headline, 150) != headline:
            blocks.append({"type": "section", "text": plain(headline)})
        metadata = [
            f"{label}: {value}"
            for label, value in rows
            if label in {"Server", "Rule", "Asked by"}
        ]
        if metadata:
            blocks.append(
                {"type": "context", "elements": [plain(" · ".join(metadata))]}
            )
        fields = []
        for label, value in rows:
            if label in {"Agent", "API key", "Tool", "Server", "Rule", "Asked by"}:
                continue
            if label == "Requests":
                blocks.append({"type": "section", "text": plain(shorten(value, 3000))})
            else:
                fields.extend((plain(label), plain(shorten(value, 2000))))
        for start in range(0, len(fields), 10):
            blocks.append({"type": "section", "fields": fields[start : start + 10]})
        if status == "pending" and not frozen and isinstance(notice, str):
            blocks.append(
                {"type": "context", "elements": [plain(shorten(notice, 2000))]}
            )
    else:
        blocks = [{"type": "section", "text": plain(shorten("\n".join(lines), 3000))}]
    if timing:
        blocks.append({"type": "context", "elements": timing})
    if ordinary:
        if timed_out:
            summary = "Approved automatically at the deadline"
        elif status == "expired":
            summary += (
                " · Quorum was not reached, so the call was refused."
                if votes
                else " · Nobody answered, so the call was refused."
            )
        elif status == "declined":
            summary = summary.replace("Declined", "Denied", 1)
        elif recipient_voted:
            summary = summary.removeprefix("Pending · ")
        if on_poll and status == "approved":
            summary += f" · {runs_later}"
    if ordinary and active:
        if summary != "Pending":
            blocks.append({"type": "context", "elements": [plain(summary)]})
        summary = pressed or consequence
    blocks.append({"type": "context", "elements": [plain(shorten(summary, 2000))]})
    if status == "pending" and not (ordinary and recipient_voted):
        if not (pressed and ordinary):
            blocks.append({"type": "actions", "elements": buttons})
    else:
        from html import escape

        url = escape(buttons[-1]["url"], quote=False)
        link_label = "Open case" if ordinary else "Open in Preloop"
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"<{url}|{link_label}>"}],
            }
        )
    fallback = "\n".join(
        filter(
            None,
            (
                shorten("\n".join([summary, *lines]), 2850),
                asked,
                deadline_text,
                buttons[-1]["url"],
            ),
        )
    )
    if ordinary:
        fallback = "\n".join(
            filter(
                None,
                [
                    summary if note else "",
                    headline,
                    who,
                    deadline_text,
                    buttons[-1]["url"],
                ],
            )
        )
    return {
        "text": shorten(fallback, 4000),
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        "blocks": blocks,
    }, status == "pending"


def decline_modal(
    receipt: str, ordinary: bool = True, *, required: bool = False
) -> dict[str, Any]:
    """Keep the original delivery reference in Slack's signed modal state."""
    return {
        "type": "modal",
        "callback_id": "decline",
        "private_metadata": receipt,
        "title": plain("Deny request" if ordinary else "Decline request"),
        "submit": plain("Deny" if ordinary else "Decline"),
        "close": plain("Cancel"),
        "blocks": [_reason_input(required=required)],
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
    actor = None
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
                db,
                str(connection.account_id),
                vote.get("user_id"),
                shared=actor is None,
            )
            names.append(
                f"{name} ({decision})" if request.status == "pending" else name
            )
    names = list(dict.fromkeys(names))
    if person := closed_by(request):
        names = [
            approval_user_label(
                db, str(connection.account_id), person, shared=actor is None
            )
        ]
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
    # A legacy receipt or a hidden first post must never expand on an edit.
    direct = actor is not None
    enabled = content_settings(account)["direct_messages" if direct else "channels"]
    show_content = (
        not row.provider_message_id or payload.get("show_content") is True
    ) and content_allowed(db, account, request, direct=direct, actor=actor)
    if show_content:
        payload["show_content"] = True
    message, pending = approval_message(
        request,
        row.id,
        names,
        asked=payload.get("chat_recipient_context", "") if actor is not None else "",
        frozen=frozen,
        recipient_voted=recipient_voted,
        linked=actor is not None,
        show_content=show_content,
        requester=slack_requester(db, request, actor),
        api_key_name=api_key.name if api_key else None,
    )
    excerpt = None
    if (
        pending
        and payload.get("personal_approval")
        and actor is not None
        and not enabled
        and policy_review(request)
        and can_receive_original(db, actor, request)
    ):
        original = pending_original(request)
        if original is not None:
            excerpt = held_excerpt(request, original, 480)

    # Persist a digest of metadata only. The excerpt is rendered at delivery.
    digest = hashlib.sha256(
        json.dumps([message, excerpt is not None]).encode()
    ).hexdigest()
    if excerpt:
        message["blocks"].insert(1, excerpt_block(excerpt))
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
            payload["delivered_at"] = datetime.utcnow().isoformat() + "Z"
            if request.status == "expired" or (
                request.status == "pending" and not pending
            ):
                payload["posted_after_expiry"] = True
        payload["digest"] = digest
    recipient_id = UUID(payload["actor_id"]) if payload.get("actor_id") else None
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


async def _acknowledge_decision(
    config: ChatProviderConfig,
    channel: str,
    ts: str,
    receipt_id: UUID,
    decision_id: UUID,
    message: dict[str, Any],
) -> None:
    """Replace the buttons as soon as the signed callback has been acknowledged."""
    from preloop.models.db.session import get_session_factory

    try:
        await _interaction_response(
            config,
            "chat.update",
            channel=channel,
            ts=ts,
            **message,
        )
    finally:
        with get_session_factory()() as db:
            crud_chat.finish_slack_ack(db, receipt_id, decision_id)


def _deadline_paused(db: Session, request: models.ApprovalRequest) -> bool:
    """Respect account holds when checking a late press."""
    from preloop.models.crud import crud_account_halt

    return bool(
        crud_account_halt.approval_frozen(db, request.account_id, request.expires_at)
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
            receipt, version = _read_ref(view["private_metadata"])
            values = view.get("state", {}).get("values", {})
            if action == "approve":
                reason = values.get("reason", {}).get("reason", {}).get("value") or ""
            elif action == "answer":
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
            if action not in {"approve", "review", "decline", "answer"}:
                raise ValueError()
            receipt, version = _read_ref(button["value"])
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
    request = crud_approval_request.get(
        db, id=request_id, account_id=str(connection.account_id)
    )
    username = interaction["user"].get("username")
    handle = (
        "@" + username
        if isinstance(username, str) and username and len(username) <= 80
        else None
    )
    identity = crud_chat.identity(db, connection.id, external_user_id=user_id)
    if identity and handle and (identity.provider_state or {}).get("handle") != handle:
        crud_chat.identities.update(
            db,
            db_obj=identity,
            obj_in={
                "provider_state": {**(identity.provider_state or {}), "handle": handle}
            },
        )
    if identity is None:
        proof = crud_chat.offer_slack_link(db, connection, user_id, handle)
        link = console_url(
            f"/console/settings/chat#slack-link={connection.id}.{user_id}.{proof}"
        )
        background.add_task(
            _interaction_response,
            config,
            "chat.postEphemeral",
            channel=channel,
            user=user_id,
            text=f"<{link}|Link your Preloop user> and press the button again.",
        )
        return {}
    elif (
        actor is None
        or request is None
        or (
            request.expires_at
            and request.expires_at <= datetime.utcnow()
            and not _deadline_paused(db, request)
        )
        or not has_permission(actor, "view_approvals", db)
        or (row.payload.get("actor_id") and row.payload["actor_id"] != str(actor.id))
        or not crud_chat.eligible_approver(db, actor, request_id)
        or not has_permission(actor, "decide_approvals", db)
    ):
        background.add_task(
            _interaction_response,
            config,
            "chat.postEphemeral",
            channel=channel,
            user=user_id,
            text="This request is closed or you are not an eligible approver.",
        )
        return {}
    show_content = False
    if row.payload.get("show_content") is True:
        account = crud_account.get(db, id=connection.account_id)
        if account and content_allowed(
            db, account, request, direct=bool(row.payload.get("actor_id")), actor=actor
        ):
            ChatBroker(db, connection, user_id, None).authorize_resource(
                "approval_request", str(request_id), "view_approvals"
            )
            show_content = True
    requester = slack_requester(
        db, request, actor if row.payload.get("actor_id") else None
    )
    name = None
    if ordinary_call(request):
        api_key = (
            crud_api_key.get(
                db, id=request.api_key_id, account_id=str(request.account_id)
            )
            if request.api_key_id and not request.managed_agent_name
            else None
        )
        name = api_key.name if api_key else None
    note = (request.rule_context or {}).get("connection_note_review") is True
    if note and not row.payload.get("actor_id"):
        raise ChatProviderError("Open the full request to decide.")
    required = requires_reason(request)
    if required and (
        (submission and action != "answer" and not reason.strip())
        or (action == "approve" and not ordinary_call(request))
    ):
        # A modal or button can predate a change to the route.
        link = console_url(f"/console/approval/{request.id}")
        background.add_task(
            _interaction_response,
            config,
            "chat.postEphemeral",
            channel=channel,
            user=user_id,
            text=f"A reason is required. <{link}|Open in Preloop> to decide.",
        )
        return {}
    if action == "review" or (action == "approve" and ordinary_call(request)):
        if not ordinary_call(request):
            raise ChatProviderError("Invalid Slack action")
        if not submission and (
            required
            or action == "review"
            or call_blocks(request, name, requester, show_content=show_content)[-1]
        ):
            background.add_task(
                _interaction_response,
                config,
                "views.open",
                trigger_id=event,
                view=review_modal(
                    request,
                    _shown_ref(receipt, request),
                    name,
                    requester,
                    show_content=show_content,
                ),
            )
            return {}
        if submission and "submit" not in review_modal(
            request, str(receipt), name, requester, show_content=show_content
        ):
            raise ChatProviderError("Invalid Slack action")
    elif not submission and action in {"decline", "answer"} and (not note or required):
        view = (
            answer_modal(str(receipt))
            if action == "answer"
            else decline_modal(
                _shown_ref(receipt, request), ordinary_call(request), required=required
            )
        )
        headline, _ = approval_context_for_request(
            request, api_key_name=name, requester=requester, slack=True
        )
        view["blocks"].insert(0, {"type": "section", "text": plain(headline)})
        background.add_task(
            _interaction_response,
            config,
            "views.open",
            trigger_id=event,
            view=view,
        )
        return {}
    if submission or action == "approve" or (note and action == "decline"):
        nonce = str(uuid4())
        decision = crud_chat.receive(
            db,
            connection=connection,
            external_user_id=user_id,
            event_id="slack-action:" + hashlib.sha256(event.encode()).hexdigest(),
            next_attempt_at=datetime.utcnow() + timedelta(seconds=10)
            if action != "answer"
            else None,
            payload={
                "ack_nonce": nonce,
                "receipt_id": str(receipt),
                "slack_decision": str(request_id),
                "approved": action == "approve",
                "arguments_version": version,
                "comment": reason,
                "answer": answer,
                "actor_id": str(actor.id),
                "channel_id": channel,
            },
        )
        if action != "answer" and decision.payload.get("ack_nonce") == nonce:
            progress = "Approving…" if action == "approve" else "Denying…"
            if ordinary_call(request):
                message, _ = approval_message(
                    request,
                    receipt,
                    [],
                    asked=row.payload.get("chat_recipient_context", ""),
                    requester=requester,
                    api_key_name=name,
                    pressed=progress,
                    show_content=show_content,
                )
            else:
                status = "Approving..." if action == "approve" else "Declining..."
                headline, _ = approval_context_for_request(
                    request, requester=requester, slack=True
                )
                text = f"{status} {headline}"
                message = {
                    "text": text,
                    "mrkdwn": False,
                    "blocks": [{"type": "section", "text": plain(text)}],
                }
            background.add_task(
                _acknowledge_decision,
                config,
                channel,
                row.provider_message_id,
                receipt,
                decision.id,
                message,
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
        broker.approval_button = (request_id, actor.id)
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
                    **(
                        {"arguments_version": row.payload["arguments_version"]}
                        if row.payload.get("arguments_version") is not None
                        else {}
                    ),
                },
            )
    except HTTPException as exc:
        crud_chat.wake_slack_approval(db, UUID(row.payload["receipt_id"]))
        end_read_transaction(db)
        await slack_post(
            config,
            "chat.postEphemeral",
            user=row.external_user_id,
            channel=row.payload["channel_id"],
            text=(
                "An approver changed the arguments after you opened this. "
                "Nothing was decided. Read the new values and decide again."
                if exc.status_code == 409 and row.payload["approved"]
                else exc.detail
                if row.payload.get("answer") is not None
                and exc.status_code == 422
                and isinstance(exc.detail, str)
                else "Preloop declined this action. Open the request in Preloop to review its status and permissions."
            ),
        )
        raise
    if receipt_id := row.payload.get("receipt_id"):
        crud_chat.wake_slack_approval(db, UUID(receipt_id))
    crud_chat.transition(db, row, "delivered")
