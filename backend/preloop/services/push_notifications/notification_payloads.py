"""Notification payload templates for Apple Push Notifications."""

import copy
import json
from datetime import datetime
from typing import Any, Dict, Optional

from preloop.models.schemas.approval_request import (
    classify_approval_risk,
    is_question_tool,
)

from preloop.services.approval_review import Excerpt, Review
from preloop.services.push_notifications.whole_call import (
    SUMMARY_NOTE,
    shows_whole_call,
)
from preloop.utils.approval_origin import is_asking_tool, shown_tool_name
from preloop.utils.reserved_arguments import RESERVED_ARGUMENTS
from preloop.utils.visible_text import visible_text

# APNs rejects alert payloads over 4096 bytes with 413 PayloadTooLarge. Keep a
# margin for the proxy envelope and JSON encoder differences.
APNS_MAX_PAYLOAD_BYTES = 4096
PUSH_PAYLOAD_BUDGET_BYTES = 3584


# The apps offer Approve and Decline on every other approval category, also on
# a summary, which says that it is one. Here the server kept part of the call
# back or an answer form is needed, so they only open the request. Older apps do
# not know the category and show no actions.
REVIEW_CATEGORY = "REVIEW_APPROVAL"


def compact_runner_flow(runner_flow: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only the runner flow facts a notification card renders.

    The full snapshot (repositories, directory, labels) can exceed the APNs
    payload limit once it is duplicated into the ``data`` block. Clients fetch
    the rest from the API when the request is opened.

    Args:
        runner_flow: ``rule_context.runner_flow`` snapshot.

    Returns:
        A small dict with the same key shape.
    """
    compact: Dict[str, Any] = {}
    runner = runner_flow.get("runner")
    if isinstance(runner, dict) and runner.get("name"):
        compact["runner"] = {"name": str(runner["name"])[:80]}
    flow = runner_flow.get("flow")
    if isinstance(flow, dict):
        compact["flow"] = {
            key: str(flow[key])[:120] for key in ("id", "name") if flow.get(key)
        }
    for key in ("harness", "model", "scope"):
        if runner_flow.get(key):
            compact[key] = str(runner_flow[key])[:80]
    return compact


def payload_size(payload: Dict[str, Any]) -> int:
    """Return the encoded JSON size of a push payload in bytes.

    Args:
        payload: Push payload dict.

    Returns:
        UTF-8 byte length of the compact JSON encoding.
    """
    return len(
        json.dumps(
            payload, separators=(",", ":"), ensure_ascii=False, default=str
        ).encode("utf-8")
    )


_MIN_TEXT = 20
_FALLBACK_BODY = "Open Preloop to decide."
# The longest ask the server writes (approval_summary.SUMMARY_MAX_CHARS).
_ASK_LIMIT = 400


def _set_custom(payload: Dict[str, Any], key: str, value: Any) -> None:
    """Write a custom key at the top level and in ``data`` when present."""
    for block in (payload, payload.get("data")):
        if isinstance(block, dict) and key in block:
            block[key] = value


def _drop_custom(payload: Dict[str, Any], key: str) -> None:
    """Remove a custom key from the top level and from ``data``."""
    payload.pop(key, None)
    if isinstance(payload.get("data"), dict):
        payload["data"].pop(key, None)


def _clip(text: str, limit: int) -> str:
    """Clip ``text`` to ``limit`` characters with an ellipsis."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fit_payload(
    payload: Dict[str, Any], budget: int, lead: str = ""
) -> Dict[str, Any]:
    """Trim a push payload until it fits ``budget`` bytes.

    Steps, each taken only while the payload is still too large: drop
    descriptive custom keys; shorten alert text; drop the option list as a
    unit if it still cannot fit. Decision values must stay exact. Halve alert text
    down to a floor; finally replace the body with a fixed prompt and keep
    only routing keys. Every loop strictly shrinks its text, so it ends.

    Args:
        payload: Approval push payload with ``aps`` and ``data`` blocks.
        budget: Maximum encoded size in bytes.
        lead: Start of the body that is never cut.

    Returns:
        The same payload, trimmed in place.
    """

    def fits() -> bool:
        return payload_size(payload) <= budget

    for key in ("runner_flow", "summary", "rule_name", "agent_name"):
        if fits():
            return payload
        _drop_custom(payload, key)
    if not fits() and isinstance(payload.get("question"), str):
        _set_custom(payload, "question", _clip(payload["question"], 200))
    alert = payload.get("aps", {}).get("alert", {})
    for key in ("body", "subtitle", "title"):
        kept = lead if key == "body" else ""
        while not fits():
            text = (alert.get(key) or "").removeprefix(kept)
            if len(text) <= _MIN_TEXT + 1:
                break
            alert[key] = kept + _clip(text, max(_MIN_TEXT + 1, len(text) // 2))
            _set_custom(payload, key, alert[key])
    if not fits() and payload.get("question_options"):
        _drop_custom(payload, "question_options")
        _set_custom(payload, "requires_open", True)
        if not payload.get("external_decision"):
            payload["aps"]["category"] = "QUESTION_REQUEST"
    if not fits() and "question" in payload:
        _drop_custom(payload, "question")
    if not fits():
        # Last resort: a deliverable prompt beats a rejected push.
        for key in ("question", "external_url"):
            _drop_custom(payload, key)
        alert["body"] = lead + _FALLBACK_BODY
        alert["subtitle"] = _clip(alert.get("subtitle") or "", _MIN_TEXT + 1)
        alert["title"] = _clip(alert.get("title") or "", _MIN_TEXT + 1)
        _set_custom(payload, "body", alert["body"])
        _set_custom(payload, "title", alert["title"])
    return payload


def budget_push_data(
    *,
    budget_name: Optional[str] = None,
    resets_at: Optional[datetime] = None,
    policy_id: Optional[str] = None,
    account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Fields that name one budget and open it, for every budget push.

    Args:
        budget_name: Name of the budget, as the console shows it.
        resets_at: When the period ends; None when it never does.
        policy_id: Budget to open.
        account_id: Account in which the budget can be opened.

    Returns:
        The given fields. FCM turns every value into text, so a missing one
        is left out instead of arriving as "None".
    """
    data: Dict[str, Any] = {}
    if budget_name:
        data["budget_name"] = budget_name
    if resets_at:
        data["resets_at"] = resets_at.isoformat()
    if policy_id:
        data["policy_id"] = policy_id
        data["url"] = f"/console/spend/budgets?policy={policy_id}"
    if account_id:
        data["account_id"] = account_id
    return data


class NotificationPayloadBuilder:
    """Builder for APNs notification payloads.

    Follows Apple's APNs payload structure with best practices.
    """

    @staticmethod
    def budget_limit_exceeded(
        *,
        limit_type: str,
        subject_type: str,
        period: str,
        limit_usd: float,
        current_spend_usd: float,
        body: str,
        subtitle: Optional[str] = None,
        budget_name: Optional[str] = None,
        resets_at: Optional[datetime] = None,
        policy_id: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build payload for budget soft/hard limit alerts.

        Optional values are left out of the payload when not given.

        Args:
            limit_type: 'soft' or 'hard'.
            subject_type: What the budget applies to.
            period: Budget period name.
            limit_usd: The limit that was reached.
            current_spend_usd: Spend in the current period.
            body: Notification body.
            subtitle: Replaces the default "subject and period" line.
            budget_name: Name of the budget, as the console shows it.
            resets_at: When the period ends; None when it never does.
            policy_id: Budget to open.
            account_id: Account in which the budget can be opened.

        Returns:
            APNs payload dictionary.
        """
        title = f"Budget {limit_type.capitalize()} Limit Exceeded"
        custom_data = {
            "type": "budget_limit_exceeded",
            "limit_type": limit_type,
            "subject_type": subject_type,
            "period": period,
            "limit_usd": limit_usd,
            "current_spend_usd": current_spend_usd,
            **budget_push_data(
                budget_name=budget_name,
                resets_at=resets_at,
                policy_id=policy_id,
                account_id=account_id,
            ),
        }
        return {
            "aps": {
                "alert": {
                    "title": title,
                    "subtitle": subtitle or f"{subject_type} · {period}",
                    "body": body,
                },
                "sound": "default",
                "category": "BUDGET_ALERT",
                "thread-id": "budget-alerts",
                "interruption-level": "time-sensitive"
                if limit_type == "hard"
                else "active",
            },
            **custom_data,
            "data": custom_data,
        }

    @staticmethod
    def new_approval_request(
        request_id: str,
        tool_name: str,
        priority: str = "medium",
        expires_at: Optional[datetime] = None,
        agent_reasoning: Optional[str] = None,
        tool_args: Optional[Dict[str, Any]] = None,
        summary: Optional[str] = None,
        rule_context: Optional[Dict[str, Any]] = None,
        agent_name: Optional[str] = None,
        runtime_session_id: Optional[str] = None,
        external_url: Optional[str] = None,
        account_id: Optional[str] = None,
        timeout_notice: Optional[str] = None,
        policy_review: Optional[Review] = None,
        excerpt: Optional[Excerpt] = None,
        escalated: bool = False,
        include_caller_in_title: bool = False,
        review_required: bool = False,
    ) -> Dict[str, Any]:
        """Build payload for new approval request.

        This is the PRIMARY notification type.

        Args:
            request_id: Approval request UUID.
            tool_name: Name of tool requiring approval.
            priority: 'low', 'medium', 'high', or 'urgent'.
            expires_at: Request expiration time.
            agent_reasoning: Agent's explanation (truncated to 100 chars).
            tool_args: Tool arguments to show in notification body.
            summary: Plain-language ask shown as the notification body when set.
            rule_context: Snapshot of the rule that gated the call. Only the
                rule NAME travels in a push: an expression does not fit and
                truncating one would misrepresent it. Clients fetch the full
                context from the API when the request is opened.
            agent_name: The agent that asked, when known. A push is decided on
                a phone with no page to open, so who asked belongs in the
                notification rather than only behind a tap.
            runtime_session_id: Authenticated runtime session for non-native calls.
            external_url: Destination for external decisions.
            account_id: Account in which the request can be opened.
            timeout_notice: Deadline for automatic approval, when enabled.
            policy_review: Question, rule, and reason for a policy hold.
            excerpt: Held-content excerpt for an eligible device.
            escalated: Whether the original approval window elapsed.
            include_caller_in_title: Use the title for transports without subtitles.
            review_required: The server kept part of the call back, so the
                request must be opened before it is approved. A call that is
                only shortened here keeps its actions and says so.

        Returns:
            APNs payload dictionary.
        """
        args = tool_args or {}
        is_question = is_question_tool(tool_name, args, rule_context)
        options = args.get("options", args.get("question_options"))
        question_options = (
            [option for option in options if isinstance(option, str) and option.strip()]
            if isinstance(options, list)
            else []
        )
        allow_free_text = bool(args.get("allow_free_text", True))
        # On any other call these are arguments of the tool.
        schema = (
            args.get("input_schema")
            if is_asking_tool(tool_name, args, rule_context)
            else None
        )
        has_answer_form = isinstance(schema, dict) and isinstance(
            schema.get("properties"), dict
        )
        items = args.get("items")
        has_question_items = isinstance(items, list) and bool(items)
        requires_open = (
            bool(external_url)
            or has_answer_form
            or (is_question and (has_question_items or len(question_options) > 4))
            or (review_required and not is_question)
        )

        # Customize alert based on priority
        if is_question:
            title = "Agent question"
            if priority == "urgent":
                title = "🚨 Agent question (urgent)"
                sound = "critical.caf"
                interruption_level = "critical"
            elif priority == "high":
                title = "⚠️ Agent question"
                sound = "default"
                interruption_level = "time-sensitive"
            else:
                sound = "default"
                interruption_level = "active"
        elif priority == "urgent":
            title = "🚨 URGENT: Approval Needed"
            sound = "critical.caf"  # Must exist in app bundle
            interruption_level = "critical"
        elif priority == "high":
            title = "⚠️ High Priority Approval"
            sound = "default"
            interruption_level = "time-sensitive"
        else:
            title = "New Approval Request"
            sound = "default"
            interruption_level = "active"

        risk_level = classify_approval_risk(tool_name, args, rule_context)
        # The apps draw a question for the bare name, whatever the kind says.
        tool_name = shown_tool_name(tool_name, args, rule_context)
        category = "APPROVAL_REQUEST"
        if is_question:
            if not requires_open and 2 <= len(question_options) <= 4:
                category = f"QUESTION_{len(question_options)}_OPTIONS"
            else:
                category = "QUESTION_REQUEST"
        elif risk_level == "low":
            category = "LOW_RISK_APPROVAL"

        # Format tool name nicely
        tool_display = (
            "Question" if is_question else tool_name.replace("_", " ").title()
        )
        question = args.get("question") if is_question else None
        ask_text = str(question or summary or "").strip() or None
        if not is_question:
            from preloop.services.mcp_catalog import amount_phrases

            money = amount_phrases(tool_name, args)
            if money:
                # Put the amount first when the supplied summary omitted it,
                # so the lock screen keeps it when truncating a long ask.
                visible_ask = (ask_text or "")[: _ASK_LIMIT - 3]
                amounts = [phrase for _, phrase in money if phrase not in visible_ask]
                ask_text = "\n".join(amounts + ([ask_text] if ask_text else []))
        asker = (agent_name or "").strip() or None
        # The subtitle is the "what and who" line. Without a name it stays the
        # tool alone, which is what every notification said before.
        subtitle_text = f"{tool_display} · {asker}" if asker else tool_display

        if ask_text:
            # Summary is the primary ask; tool name stays as subtitle context.
            subtitle = subtitle_text
            body = ask_text
            if len(ask_text) > _ASK_LIMIT:
                body = ask_text[: _ASK_LIMIT - 3] + "..."
        else:
            subtitle = subtitle_text
            # Build body with tool args for context
            body_parts = []

            # Add key tool args (limit to fit notification)
            if tool_args:
                # Prioritize important args, limit total length
                arg_strs = []
                total_len = 0
                for key, value in tool_args.items():
                    # Preloop's own fields are not part of the call.
                    if key in RESERVED_ARGUMENTS:
                        continue
                    if key in ["content", "body", "message"]:
                        continue
                    # Format value (truncate if too long)
                    val_str = str(value)
                    if len(val_str) > 50:
                        val_str = val_str[:47] + "..."
                    arg_str = f"{key}: {val_str}"
                    if total_len + len(arg_str) > 150:
                        break
                    arg_strs.append(arg_str)
                    total_len += len(arg_str) + 2
                if arg_strs:
                    body_parts.append(" | ".join(arg_strs))

            # Add reasoning if no args or space remaining
            if agent_reasoning and len(" ".join(body_parts)) < 100:
                reasoning_preview = agent_reasoning[:80]
                if len(agent_reasoning) > 80:
                    reasoning_preview += "..."
                body_parts.append(reasoning_preview)

            # Fallback if no context. A named agent is named: "AI agent needs
            # approval" is what the console used to say too, and it is not a
            # thing anyone can look up.
            if not body_parts:
                body_parts.append(
                    f"{asker or 'AI agent'} needs approval for {tool_display}"
                )

            body = "\n".join(body_parts) if len(body_parts) > 1 else body_parts[0]

        from preloop.utils.approval_origin import approval_origin_text

        if escalated:
            title = "Escalated Approval"
        if include_caller_in_title and asker:
            # FCM questions display data.title. Build both copies before fitting.
            title = f"{title} · {_clip(' '.join(asker.split()), 120)}"
            subtitle = tool_display
        if policy_review:
            body = "\n".join(
                [
                    _clip(policy_review.question, 240),
                    f"Rule: {_clip(policy_review.rule, 80)}",
                    f"Reason: {_clip(policy_review.reason, 120)}",
                    *([excerpt.plain()] if excerpt else ["Open Preloop to review."]),
                ]
            )
        if timeout_notice:
            body = f"{timeout_notice}\n{body}"
        origin_text = approval_origin_text(args, runtime_session_id)
        if origin_text:
            subtitle = f"{subtitle} · {origin_text}"
        # The system draws this text as it is while the app is in the
        # background. Written out before the size is fitted.
        title, subtitle, body = map(visible_text, (title, subtitle, body))

        if not is_question and requires_open:
            category = REVIEW_CATEGORY

        # Custom data for app routing (used by both iOS and Android)
        custom_data = {
            "type": "question" if is_question else "new_approval_request",
            "approval_request_id": request_id,
            "request_kind": "question" if is_question else "approval",
            "has_answer_form": has_answer_form,
            "requires_open": requires_open,
            "tool_name": tool_name,
            "priority": priority,
            "risk_level": risk_level,
        }
        if account_id:
            custom_data["account_id"] = account_id
        if external_url:
            custom_data["external_url"] = external_url
            custom_data["external_decision"] = True
            category = "EXTERNAL_APPROVAL"
            body = "Decide on the external service."
        else:
            custom_data["request_path"] = f"/console/approval/{request_id}"
        if ask_text:
            custom_data["summary"] = ask_text
        if asker:
            # Clients render "who asked" on the approval card without a fetch.
            custom_data["agent_name"] = asker
        rule_name = (rule_context or {}).get("rule_name")
        if rule_name:
            # Name only. The expression belongs on a surface that can show it
            # in full; a clipped CEL expression reads as a different rule.
            custom_data["rule_name"] = str(rule_name)
        runner_flow = (rule_context or {}).get("runner_flow")
        if isinstance(runner_flow, dict):
            # Runner owner consent: the device, flow and harness the owner
            # is asked to allow, so the card reads without a fetch.
            custom_data["runner_flow"] = compact_runner_flow(runner_flow)
        if expires_at:
            custom_data["expires_at"] = expires_at.isoformat()
        if is_question:
            custom_data["is_question"] = True
            custom_data["question"] = str(args.get("question") or ask_text or "")
            custom_data["question_options"] = question_options
            custom_data["allow_free_text"] = allow_free_text
            custom_data["free_text_only"] = (
                allow_free_text and not question_options and not requires_open
            )

        def assemble(whole: Optional[bool], note: str) -> Dict[str, Any]:
            """Write the payload around one version of the alert text."""
            custom = dict(custom_data)
            if whole is not None:
                custom["shows_whole_call"] = whole
            return {
                "aps": {
                    "alert": {
                        "title": title,
                        "subtitle": subtitle,
                        "body": note + body,
                    },
                    "sound": sound,
                    "badge": 1,  # iOS will auto-increment
                    "category": category,
                    "thread-id": "approval-requests",
                    "interruption-level": interruption_level,
                    "relevance-score": 1.0 if priority in ["urgent", "high"] else 0.5,
                },
                # Custom data at top level for iOS backward compatibility
                **custom,
                # Data block for Android/FCM deep-linking (include title/body for
                # data-only display paths)
                "data": {
                    **custom,
                    "title": title,
                    "body": note + body,
                },
            }

        if is_question:
            return _fit_payload(assemble(None, ""), PUSH_PAYLOAD_BUDGET_BYTES)
        # A policy hold's text is about the held content, and its arguments are
        # not passed in, so an empty comparison would say yes.
        policy_hold = policy_review is not None or excerpt is not None
        if not (requires_open or policy_hold) and shows_whole_call(
            tool_name=tool_name,
            arguments=args,
            title=title,
            # Only direct APNs draws a second line.
            subtitle="" if include_caller_in_title else subtitle,
            body=body,
        ):
            payload = assemble(True, "")
            fitted = _fit_payload(copy.deepcopy(payload), PUSH_PAYLOAD_BUDGET_BYTES)
            if fitted["aps"]["alert"] == payload["aps"]["alert"]:
                return fitted
        # The first line, because a collapsed alert shows only that one of the
        # body on Android; iOS shows up to four. The external service shows its
        # own request.
        note = "" if external_url else f"{SUMMARY_NOTE}\n"
        return _fit_payload(assemble(False, note), PUSH_PAYLOAD_BUDGET_BYTES, note)

    @staticmethod
    def request_expiring_soon(
        request_id: str, tool_name: str, minutes_remaining: int
    ) -> Dict[str, Any]:
        """Build payload for expiring request reminder.

        Args:
            request_id: Approval request UUID.
            tool_name: Name of tool requiring approval.
            minutes_remaining: Minutes until expiration.

        Returns:
            APNs payload dictionary.
        """
        tool_display = tool_name.replace("_", " ").title()

        return {
            "aps": {
                "alert": {
                    "title": "⏰ Request Expiring Soon",
                    "subtitle": tool_display,
                    "body": f"{SUMMARY_NOTE}\nApproval request expires in "
                    f"{minutes_remaining} minutes",
                },
                "sound": "default",
                "badge": 1,
                "category": "APPROVAL_REQUEST",
                "interruption-level": "time-sensitive",
            },
            "type": "request_expiring_soon",
            "shows_whole_call": False,
            "approval_request_id": request_id,
            "tool_name": tool_name,
            "minutes_remaining": minutes_remaining,
        }

    @staticmethod
    def request_expired(request_id: str, tool_name: str) -> Dict[str, Any]:
        """Build payload for expired request.

        Args:
            request_id: Approval request UUID.
            tool_name: Name of tool requiring approval.

        Returns:
            APNs payload dictionary.
        """
        return {
            "aps": {
                "alert": {
                    "title": "Request Expired",
                    "subtitle": tool_name.replace("_", " ").title(),
                    "body": "An approval request has expired",
                },
                "sound": "default",
                "badge": 0,  # Clear badge
            },
            "type": "request_expired",
            "approval_request_id": request_id,
            "tool_name": tool_name,
        }

    @staticmethod
    def request_resolved(
        request_id: str, tool_name: str, resolved_by: str, decision: str
    ) -> Dict[str, Any]:
        """Build payload for resolved request (by another user).

        Args:
            request_id: Approval request UUID.
            tool_name: Name of tool requiring approval.
            resolved_by: Name of user who resolved the request.
            decision: Decision made ('approved' or 'declined').

        Returns:
            APNs payload dictionary.
        """
        return {
            "aps": {
                "alert": {
                    "title": "Request Resolved",
                    "subtitle": tool_name.replace("_", " ").title(),
                    "body": f"{resolved_by} {decision} this request",
                },
                "sound": "default",
                "badge": 0,
            },
            "type": "request_resolved",
            "approval_request_id": request_id,
            "tool_name": tool_name,
            "resolved_by": resolved_by,
            "decision": decision,
        }
