"""Presentation and access checks for policy-held approval content."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from preloop.models import models
from sqlalchemy.orm import Session

EMAIL_CONTENT_SETTING = "approval_email_held_content"


@dataclass(frozen=True)
class Review:
    """Safe metadata for a policy hold."""

    question: str
    rule: str
    reason: str


def note_fields(
    arguments: dict[str, Any], *, full: bool = False
) -> list[tuple[str, str]]:
    """Show plain note text with the same visible controls as the request page."""
    from preloop.utils.visible_text import visible_text

    fields: list[tuple[str, str]] = []
    if full:
        if current := arguments.get("current_note"):
            fields.append(("Current note", visible_text(current)))
        else:
            fields.append(("Current note (empty)", "No note set."))
    if note := arguments.get("note"):
        fields.append(("Proposed note", visible_text(note)))
    else:
        fields.append(("Proposed removal", "Remove the note for all agents."))
    fields.append(("Agent reason", visible_text(arguments.get("reason") or "")))
    return fields


def policy_review(
    request: models.ApprovalRequest, *, caller: str | None = None
) -> Review | None:
    """Describe the same policy decision as the console approval page."""
    context = getattr(request, "rule_context", None)
    if not isinstance(context, dict):
        return None
    if context.get("connection_note_review") is True:
        return Review(
            "Replace the note for all agents on their next connection?",
            "Note for agents",
            "A tool manager must approve. Open the request for the full comparison.",
        )
    source = context.get("source")
    if source not in ("model_io_rule", "sensitive_data_rule"):
        return None
    args = request.tool_args or {}
    target = context.get("target") or args.get("target")
    requester = (
        caller
        or request.managed_agent_name
        or (
            str(request.managed_agent_id)[:8]
            if getattr(request, "managed_agent_id", None)
            else None
        )
        or (args.get("requester") if source == "model_io_rule" else None)
        or "AI agent"
    )
    model = args.get("model") or "the model"
    action = f"run {request.tool_name}"
    if source == "model_io_rule":
        action = (
            f"receive a response from {model}"
            if target == "model.response"
            else f"send a prompt to {model}"
        )
    elif target == "tool.result":
        action = f"receive the result from {request.tool_name}"
    summary = context.get("detector_summary") or {}
    reason = "The policy requires approval."
    clause = ""
    if summary.get("classifier.flagged"):
        classifier = summary.get("classifier.name") or "sensitive-info"
        category = summary.get("classifier.category") or "sensitive"
        confidence = summary.get("classifier.confidence")
        score = (
            f" (confidence {confidence:.2f})"
            if isinstance(confidence, (int, float))
            else ""
        )
        finding = f"the {classifier} classifier flagged as {category}{score}"
        clause = f" that {finding}"
        reason = f"Content {finding}."
    elif summary.get("pii.found"):
        clause = " with content flagged by the sensitive data policy"
        reason = "The sensitive data policy flagged content."
    return Review(
        f"{requester} wants to {action}{clause}. Allow it?",
        str(context.get("rule_name") or "Sensitive data policy"),
        str(context.get("explanation") or reason),
    )


def pending_original(request: models.ApprovalRequest) -> dict[str, Any] | None:
    """Unseal a live request after the caller has checked recipient access."""
    from preloop.services.sensitive_data.reference import (
        SEALED_ARGS_KEY,
        unseal_original,
    )

    if (
        request.status != "pending"
        or (request.rule_context or {}).get("approver_view") == "redacted"
        or (
            request.expires_at
            and request.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC)
        )
    ):
        return None
    sealed = (request.tool_args or {}).get(SEALED_ARGS_KEY)
    return unseal_original(sealed) if sealed else None


def can_receive_original(
    db: Session, user: models.User, request: models.ApprovalRequest
) -> bool:
    """Check account membership, approval permissions and workflow eligibility."""
    from preloop.api.auth.permissions import has_permission
    from preloop.models.crud import crud_chat

    return (
        user.is_active
        and user.account_id == request.account_id
        and has_permission(user, "view_approvals", db)
        and has_permission(user, "decide_approvals", db)
        and request.requester_session_digest
        != models.ApprovalRequest.UNKNOWN_LEGACY_REQUESTER
        and crud_chat.eligible_approver(db, user, request.id)
    )


@dataclass(frozen=True)
class Excerpt:
    """A clipped piece of held content with one marked span."""

    before: str
    flagged: str
    after: str

    def plain(self) -> str:
        """Mark the flagged text in plain-text notifications."""
        return (
            self.before + (f"〔{self.flagged}〕" if self.flagged else "") + self.after
        )


def held_excerpt(
    request: models.ApprovalRequest, original: dict[str, Any], limit: int
) -> Excerpt | None:
    """Prefer a flagged span, with space for surrounding text and ellipses."""
    context = request.rule_context or {}
    segments = original.get("segments")
    target = context.get("target") or (request.tool_args or {}).get("target")
    if isinstance(segments, list) and target in (
        "model.request",
        "model.response",
        "tool.result",
    ):
        candidates = (
            (segment["text"], segment.get("spans"), segment.get("flagged"))
            for segment in segments
            if isinstance(segment, dict) and isinstance(segment.get("text"), str)
        )
    else:
        from preloop.services.sensitive_data.tool_policy import flatten_string_leaves

        spans = context.get("held_spans") or {}
        flagged = (context.get("detector_summary") or {}).get("classifier.flagged")
        candidates = (
            (text, spans.get(path), flagged)
            for path, text in flatten_string_leaves(original)
        )

    fallback = None
    for text, spans, flagged in candidates:
        if not text:
            continue
        if fallback is None:
            fallback = Excerpt(
                text[: limit - 1] + "…" if len(text) > limit else text, "", ""
            )
        for span in spans or ([[0, len(text)]] if flagged else []):
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                continue
            start, end = span
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(text)
            ):
                continue
            left = max(0, start - limit // 4)
            right = min(len(text), left + limit - 4)
            return Excerpt(
                ("…" if left else "") + text[left:start],
                text[start : min(end, right)],
                text[end:right] + ("…" if right < len(text) else ""),
            )
    return fallback
