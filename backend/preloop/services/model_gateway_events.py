"""Emission helpers for normalized model gateway runtime events."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models.crud.flow_execution import CRUDFlowExecution
from preloop.models.models.api_key import ApiKey
from preloop.models.models.api_usage import ApiUsage
from preloop.models.models.runtime_session_activity import RuntimeSessionActivity
from preloop.models.crud.runtime_session import crud_runtime_session
from preloop.models.crud.runtime_session_activity import CRUDRuntimeSessionActivity
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_BUDGET_HEALTH,
    ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
    build_account_event,
    encode_realtime_event_for_nats,
    emit_account_event,
)
from preloop.services.cache_accounting import reported_cache_miss_tokens
from preloop.services.gateway_activity_body import slim_gateway_payload
from preloop.services.gateway_stored_payload import stored_response
from preloop.services.gateway_tool_activity import normalize_tool_activity
from preloop.services.model_allowlist import is_model_not_allowed_detail
from preloop.sync.services.realtime_publisher import PERSISTED_FLAG, publish_realtime
from preloop.utils.jsonb_sanitize import sanitize_for_jsonb
from preloop.utils.request_fingerprint import public_request_fingerprint

logger = logging.getLogger(__name__)
_REDACTED_TEXT = "***REDACTED***"
# Bump when a rule starts or stops masking a shape. Stored records keep the
# version they were written with; they are not rewritten.
# 2026-11-29: known-token scrubber masks are named (url_userinfo,
# url_query_secret, authorization_header, ...) instead of credential_scrub.
REDACTION_RULESET = "2026-11-29"
REDACTION_RULE_ORDER: tuple[str, ...] = (
    "private_key",
    "authorization_bearer",
    "bearer_token",
    "keyword_assignment",
    "sk_key",
    "github_token",
    "github_fine_grained_pat",
    "gitlab_pat",
    "jwt",
    "aws_access_key_id",
    "slack_token",
    "preloop_key",
    "preloop_run_token",
    "url_userinfo",
    "url_query_secret",
    "authorization_header",
    "private_token_header",
    "gitlab_token",
    "google_api_key",
    "sensitive_field",
)
_ENUM_WORDS = frozenset({"write", "read", "none", "true", "false", "null"})
_REDACTION_MARKERS = frozenset({_REDACTED_TEXT, "[REDACTED]"})
_BARE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOTTED_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$")
# A value that starts with one of these is a format reference, not a literal.
_PLACEHOLDER = re.compile(
    r"^(?:\{\{[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*\}\}"
    r"|\{[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*\}"
    r"|%\([A-Za-z_][A-Za-z0-9_]*\)s"
    r"|%s"
    r"|<[A-Za-z_][A-Za-z0-9_]*>)"
)
# Inner text of a quote that closed the string holding the key:
# `+ token`, `+ obj.attr +`, `+ self.token +`.
_DOTTED_NAME = r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
_OPERATOR_IDENT = re.compile(
    rf"^[+\-*/%&|^]+[ \t]*{_DOTTED_NAME}"
    rf"(?:[ \t]*[+\-*/%&|^]+[ \t]*{_DOTTED_NAME})*"
    r"[ \t]*[+\-*/%&|^]*$"
)
_HEX_LITERAL = re.compile(r"^[0-9a-fA-F]{24,}$")
# Horizontal whitespace only, so `token:` at the end of a line cannot consume
# the next line. The key is the keyword itself or a key that ends in it
# (`github_token`, `client_secret`, `x-api-key`), not a longer camel-case word.
_KEYWORD_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"(?P<prefix>"
    r"(?P<q>[\"']?)"
    r"(?P<key>(?:[A-Za-z0-9]+[_-]){0,8}"
    r"(?:api[_-]?key|token|secret|password))"
    r"(?P=q)"
    r"[ \t]*[=:][ \t]*"
    r")"
    # A finished quoted literal is one value even when `+` follows it.
    # The `+` exclusion is only on the bare alternative, so
    # `password = "changeme" + suffix` still masks the literal, while
    # `'...token:' + name` is not treated as a bare partial token.
    r"(?P<value>\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'"
    r"|[^\s,;&]+(?![ \t]*\+))"
)
# token_urlsafe bodies contain an uppercase letter or a digit. The lookahead
# stops at the token so a following word cannot satisfy it. Lengths match
# token_urlsafe(24) (32 chars) and token_urlsafe(32) (43 chars).
_TOKEN_BODY = r"(?=[A-Za-z0-9_-]*[A-Z0-9][A-Za-z0-9_-]*\b)"
_TextReplacement = str | Callable[[re.Match[str]], str]


def _keyword_family(key: str) -> str:
    """Return which secret keyword a matched key ends with."""
    lowered = key.lower().replace("-", "_")
    for name in ("api_key", "password", "secret", "token"):
        if lowered == name or lowered.endswith("_" + name):
            return name
    if lowered.endswith("apikey"):
        return "api_key"
    return ""


def _unquote_assignment(value: str) -> tuple[str, bool]:
    """Split one matched value into its inner text and whether it was quoted."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1], True
    return value, False


def _is_expression(text: str) -> bool:
    """True when the value is code or a reference, not a credential literal."""
    if text.startswith("$") or "${" in text:
        return True
    if _PLACEHOLDER.match(text):
        return True
    if text.startswith(("os.environ", "process.env")):
        return True
    if "(" in text or "[" in text:
        return True
    if _DOTTED_IDENT.match(text) and not any(char.isdigit() for char in text):
        return True
    return "://" in text


def _upper_env_key(key: str) -> bool:
    """True when every letter in the key is uppercase, as in ``DB_PASSWORD``."""
    letters = [char for char in key if char.isalpha()]
    return bool(letters) and all(char.isupper() for char in letters)


def _tight_env_equals(match: re.Match[str]) -> bool:
    """True when the key is glued to ``=`` with no spaces, as in a ``.env`` line."""
    key = match.group("key")
    quote = match.group("q") or ""
    return match.group("prefix") == f"{quote}{key}{quote}="


def _replaced_span_is_marker(match: re.Match[str]) -> bool:
    """True when the rule would only rewrite an existing redaction marker.

    A second pass over ``Authorization: Bearer [REDACTED]`` must not count
    as another secret. A prefix group, when the pattern keeps one, is the
    label; the rest of the match is the value.
    """
    text = match.group(0)
    prefix = ""
    if match.lastindex:
        first = match.group(1)
        if isinstance(first, str) and text.startswith(first) and len(first) < len(text):
            prefix = first
    secret = text[len(prefix) :].strip().strip("\"'")
    return secret in _REDACTION_MARKERS


def _credential_shape(text: str) -> bool:
    """True when a bare literal is long enough and mixed enough to mask.

    Sixteen characters and two of lowercase, uppercase, and digits is the
    floor for an unquoted API-key-like literal. A 20-character value that
    also contains a digit covers a long single-case token. A single-case
    phrase with no digit is left alone: it is the same shape as a variable
    name, and a quoted literal is masked instead.
    """
    has_lower = any(char.islower() for char in text)
    has_upper = any(char.isupper() for char in text)
    has_digit = any(char.isdigit() for char in text)
    classes = sum((has_lower, has_upper, has_digit))
    if len(text) >= 16 and classes >= 2:
        return True
    return len(text) >= 20 and has_digit


def _short_password(family: str, text: str) -> bool:
    """True for a bare ``password: hunter2`` style value.

    Limited to ``password`` and ``secret`` keys. The value needs a letter and
    a digit and at least six characters, which masks ``hunter2`` and also
    ``sha256`` when it is assigned to ``password``. The same token after
    ``token`` stays visible, because that is usually a function name.
    """
    if family not in {"password", "secret"}:
        return False
    if not 6 <= len(text) <= 128:
        return False
    has_letter = any(char.isalpha() for char in text)
    has_digit = any(char.isdigit() for char in text)
    return has_letter and has_digit


def _assignment_is_secret(match: re.Match[str]) -> bool:
    """True when an assignment value should be replaced."""
    key = match.group("key")
    raw_value = match.group("value")
    inner, quoted = _unquote_assignment(raw_value)
    body = inner.strip()
    if body == "" or body in _REDACTION_MARKERS or raw_value in _REDACTION_MARKERS:
        return False
    if body.lower() in _ENUM_WORDS:
        return False
    if _is_expression(body):
        return False
    # `+ name` is source that a closing quote pulled into the value, as in
    # `'https://x-access-token:' + token`. Quote parity is not used: an
    # apostrophe in a word (`don't`) would hide a real `'hunter2'`.
    if _OPERATOR_IDENT.match(body):
        return False
    family = _keyword_family(key)
    # A quoted literal was written as a value. Mask it, including a short
    # human password. The enumerated words above are the exception.
    if quoted:
        return True
    # `.env` form: PASSWORD=opensesame. Upper-case key, `=` with no spaces,
    # and any value that is not an expression. A lower-case `password=name`
    # inside a call stays visible.
    if _upper_env_key(key) and _tight_env_equals(match):
        return True
    if _HEX_LITERAL.match(body):
        return True
    if _BARE_IDENT.match(body):
        if _short_password(family, body):
            return True
        return (
            len(body) >= 16
            and any(char.isdigit() for char in body)
            and any(char.isalpha() for char in body)
        )
    return _credential_shape(body) or _short_password(family, body)


def _redact_assignment(match: re.Match[str]) -> str:
    """Replace a credential assignment and keep the key and the quotes."""
    raw_value = match.group("value")
    if not _assignment_is_secret(match):
        return match.group(0)
    if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in "\"'":
        quote = raw_value[0]
        return f"{match.group('prefix')}{quote}{_REDACTED_TEXT}{quote}"
    return f"{match.group('prefix')}{_REDACTED_TEXT}"


# One word in lower case or with a leading capital, optionally joined by
# hyphens: ``authentication``, ``Token``, ``token-based``. That is prose.
_PROSE_WORDS = re.compile(r"^[A-Za-z][a-z]*(?:-[A-Za-z][a-z]*)*$")
# Token punctuation the closing ``\b`` left out of the match, as in
# ``bearer abcdefgh=`` or ``bearer abcdefgh~``. Whatever follows it (a
# period, a backtick, a quote) does not matter. A period alone does not
# count, so ``bearer authentication.`` stays prose.
_TOKEN_TAIL = re.compile(r"[=+/~]")


def _redact_bearer_value(match: re.Match[str]) -> str:
    """Mask the value after a bare ``bearer`` unless it is an ordinary word.

    ``bearer authentication`` and ``Bearer token-based`` are prose. A value
    with a digit, an inner capital, or a ``.``, ``_``, ``~``, ``+``, ``/``
    or ``=`` is token-shaped and is masked, including a trailing ``=``,
    ``+``, ``/`` or ``~`` that ends the value (``bearer abcdefgh=.``). An ``Authorization: Bearer``
    header is masked by its own rule before this one runs, whatever the
    value looks like.

    Args:
        match: A ``bearer_token`` match; group 1 is the keyword.

    Returns:
        The original text for prose, otherwise the keyword and the marker.
    """
    value = match.group(0)[len(match.group(1)) :].strip()
    if _PROSE_WORDS.match(value) and not _TOKEN_TAIL.match(match.string, match.end()):
        return match.group(0)
    return f"{match.group(1)} {_REDACTED_TEXT}"


_TEXT_RULES: tuple[tuple[str, re.Pattern[str], _TextReplacement], ...] = (
    (
        "private_key",
        re.compile(
            r"(?is)-----BEGIN [A-Z ]*PRIVATE KEY-----"
            r".*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        _REDACTED_TEXT,
    ),
    (
        "authorization_bearer",
        re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+"),
        rf"\1{_REDACTED_TEXT}",
    ),
    (
        "bearer_token",
        re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}\b"),
        _redact_bearer_value,
    ),
    ("keyword_assignment", _KEYWORD_ASSIGNMENT, _redact_assignment),
    # sk-proj- and sk-ant- use this same prefix, so they need no extra rule.
    ("sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"), _REDACTED_TEXT),
    (
        "github_token",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}\b"),
        _REDACTED_TEXT,
    ),
    (
        "github_fine_grained_pat",
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        _REDACTED_TEXT,
    ),
    (
        "gitlab_pat",
        re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}\b"),
        _REDACTED_TEXT,
    ),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        _REDACTED_TEXT,
    ),
    (
        "aws_access_key_id",
        re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA)[A-Z0-9]{16}\b"),
        _REDACTED_TEXT,
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[0-9]{8,}-[0-9]{8,}-[A-Za-z0-9]{16,}\b"),
        _REDACTED_TEXT,
    ),
    (
        "preloop_key",
        re.compile(
            rf"\b(?:preloop_{_TOKEN_BODY}[A-Za-z0-9_-]{{32,}}"
            rf"|(?:ci|agt|enr|whsec)_{_TOKEN_BODY}[A-Za-z0-9_-]{{43}})\b"
        ),
        _REDACTED_TEXT,
    ),
    (
        "preloop_run_token",
        re.compile(rf"\bflow_{_TOKEN_BODY}[A-Za-z0-9_-]{{43}}\b"),
        _REDACTED_TEXT,
    ),
)


def redact_sensitive_text(value: str) -> tuple[str, list[dict[str, Any]]]:
    """Mask credential-shaped text and report which rules fired.

    Args:
        value: Tool text, gateway content, or any other string.

    Returns:
        The masked text and one ``{"rule", "count"}`` entry per rule that
        replaced something, in rule order. Counts are replacements, not
        characters. Names are fixed categories and do not contain the text
        that was masked.
    """
    counts: dict[str, int] = {}
    redacted = value
    for name, pattern, replacement in _TEXT_RULES:
        hits = 0

        def replace(
            match: re.Match[str],
            replacement: _TextReplacement = replacement,
        ) -> str:
            nonlocal hits
            updated = (
                replacement(match)
                if callable(replacement)
                else match.expand(replacement)
            )
            if updated != match.group(0) and not _replaced_span_is_marker(match):
                hits += 1
            return updated

        redacted = pattern.sub(replace, redacted)
        if hits:
            counts[name] = hits
    facts = [
        {"rule": name, "count": counts[name]}
        for name, _, _ in _TEXT_RULES
        if name in counts
    ]
    return redacted, facts


def merge_redactions(
    *groups: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Add rule counts and return them in the fixed category order."""
    totals: dict[str, int] = {}
    for group in groups:
        for item in group:
            rule = str(item["rule"])
            totals[rule] = totals.get(rule, 0) + int(item["count"])
    ordered = [
        {"rule": name, "count": totals[name]}
        for name in REDACTION_RULE_ORDER
        if name in totals
    ]
    extras = [
        {"rule": name, "count": totals[name]}
        for name in totals
        if name not in REDACTION_RULE_ORDER
    ]
    return ordered + extras


crud_flow_execution = CRUDFlowExecution()
crud_runtime_session_activity = CRUDRuntimeSessionActivity(RuntimeSessionActivity)
_TEXT_CONTENT_TYPES = {"input_text", "output_text", "text"}


class ModelGatewayEventEmitter:
    """Emit one normalized runtime event per completed gateway request."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _attribute_unscoped_call(self, usage: ApiUsage) -> Optional[str]:
        """Pick the session an unscoped gateway call belongs to, if it is clear.

        A call that names no session is attributed to the principal's latest
        session only when the principal has exactly one active session. With
        two or more running at once the latest is a guess, and a wrong guess
        writes one session's model calls into another's history, so the call
        is left unattributed instead.

        Args:
            usage: The gateway usage row, with a runtime principal set.

        Returns:
            Optional[str]: The runtime session id, or None when ambiguous.
        """
        account_id = str(usage.account_id)
        principal_type = str(usage.runtime_principal_type)
        principal_id = str(usage.runtime_principal_id)
        active_count = crud_runtime_session.count_active_by_principal(
            self.db,
            account_id=account_id,
            principal_type=principal_type,
            principal_id=principal_id,
        )
        if active_count >= 2:
            logger.debug(
                "Leaving unscoped gateway call %s unattributed: principal has "
                "%d active sessions",
                usage.id,
                active_count,
            )
            return None
        latest_session = crud_runtime_session.get_latest_by_principal(
            self.db,
            account_id=account_id,
            principal_type=principal_type,
            principal_id=principal_id,
        )
        return str(latest_session.id) if latest_session else None

    def emit_for_usage(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict],
        response_payload: Optional[dict],
        suppress_previews: bool = False,
    ) -> None:
        """Persist and publish a normalized model-call event when possible."""
        event = self._build_event(
            usage=usage,
            suppress_previews=suppress_previews,
            request_payload=request_payload,
            response_payload=response_payload,
        )
        execution_id = str(usage.flow_execution_id) if usage.flow_execution_id else None
        if execution_id:
            from preloop.models.crud.execution_tool_evidence import (
                persist_tool_evidence,
            )
            from preloop.services.execution_tool_evidence import capture_tools

            persist_tool_evidence(
                self.db,
                usage=usage,
                document=capture_tools(
                    request_payload,
                    response_payload,
                    capture_content=settings.model_gateway_capture_content,
                ),
            )
            # Stored slim, like the session activity row below: only what
            # this call added, bounded in bytes. The live event published to
            # NATS further down still carries the full payload.
            crud_flow_execution.append_log(
                self.db,
                execution_id,
                {
                    **event,
                    "payload": slim_gateway_payload(
                        event["payload"],
                        max_bytes=settings.model_gateway_activity_max_stored_bytes,
                    ),
                },
                commit=True,
            )

        runtime_session_id = (
            str(usage.runtime_session_id) if usage.runtime_session_id else None
        )
        if (
            not runtime_session_id
            and not execution_id
            and usage.runtime_principal_type
            and usage.runtime_principal_id
        ):
            runtime_session_id = self._attribute_unscoped_call(usage)

        if runtime_session_id and not execution_id:
            crud_runtime_session_activity.log_model_gateway_call(
                self.db,
                account_id=str(usage.account_id),
                runtime_session_id=runtime_session_id,
                status=event["payload"].get("outcome", "success"),
                summary=None,
                flow_execution_id=execution_id,
                api_key_id=str(usage.api_key_id) if usage.api_key_id else None,
                # Stored slim: only what this call added, bounded in bytes.
                # The live event below still carries the full payload.
                metadata=slim_gateway_payload(
                    event["payload"],
                    max_bytes=settings.model_gateway_activity_max_stored_bytes,
                ),
                timestamp=usage.timestamp,
                commit=True,
            )

        # Nothing renders the raw bodies of a live event in full.
        event["payload"].update(
            {
                key: self._cap_activity_body(event["payload"][key])
                for key in ("request", "response")
            }
        )
        if execution_id and usage.account_id:
            self._publish_to_nats(event)

        if usage.account_id:
            emit_account_event(
                build_account_event(
                    account_id=str(usage.account_id),
                    topic=ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
                    event_type=event["type"],
                    payload=event["payload"],
                    runtime_session_id=event.get("runtime_session_id"),
                    execution_id=event.get("execution_id"),
                    flow_id=event.get("flow_id"),
                )
            )

            budget_payload = (event.get("payload") or {}).get("budget") or {}
            if budget_payload:
                emit_account_event(
                    build_account_event(
                        account_id=str(usage.account_id),
                        topic=ACCOUNT_TOPIC_BUDGET_HEALTH,
                        event_type="budget_health_updated",
                        payload={
                            "api_usage_id": str(usage.id),
                            "ai_model_id": str(usage.ai_model_id)
                            if usage.ai_model_id
                            else None,
                            "model_alias": usage.model_alias,
                            "provider_name": usage.provider_name,
                            "estimated_cost": usage.estimated_cost,
                            "status_code": usage.status_code,
                            "budget": budget_payload,
                        },
                        runtime_session_id=event.get("runtime_session_id"),
                        execution_id=event.get("execution_id"),
                        flow_id=event.get("flow_id"),
                    )
                )
                self._emit_budget_webhooks(usage, budget_payload)

    def _emit_budget_webhooks(self, usage: ApiUsage, budget: dict) -> None:
        """Queue budget.threshold / budget.exceeded from the gateway snapshot.

        The snapshot is recomputed on every model call, so the raw flags fire
        constantly once a limit is near. Deduplication is left to the outbox:
        the natural key names the account, scope, limit and billing month, so
        a month of calls over the same limit collapses to one delivery.

        Never raises: billing telemetry must not fail a model call.
        """
        try:
            from preloop.services.event_webhooks.emitters import emit_budget_event

            hard = bool(budget.get("hard_limit_exceeded"))
            soft = bool(budget.get("soft_limit_exceeded"))
            if not hard and not soft:
                return

            reason = budget.get("enforcement_reason") or ""
            scope = "flow" if reason.startswith("flow_") else "account"
            prefix = "flow" if scope == "flow" else "account"
            limit = budget.get(
                f"{prefix}_limit_usd" if hard else f"{prefix}_soft_limit_usd"
            )
            if limit is None:
                return
            spend = budget.get(f"{prefix}_current_spend_usd")
            hard_limit = budget.get(f"{prefix}_limit_usd")
            threshold_percent = None
            if not hard and hard_limit:
                threshold_percent = int(round(float(limit) / float(hard_limit) * 100))

            result = emit_budget_event(
                self.db,
                account_id=usage.account_id,
                exceeded=hard,
                scope=scope,
                scope_id=usage.flow_execution_id if scope == "flow" else None,
                period=datetime.now(timezone.utc).strftime("%Y-%m"),
                limit_amount=hard_limit if hard else limit,
                spent_amount=spend,
                threshold_percent=threshold_percent,
            )
            # Gateway callers can roll this session back (or skip the
            # activity-touch commit when there is no runtime session). The
            # outbox row must not ride that rollback.
            if result.delivery_ids:
                self.db.commit()
        except Exception:  # noqa: BLE001 - a webhook must not fail a model call
            logger.debug("Failed to queue budget webhook event", exc_info=True)

    def _publish_to_nats(self, event: dict) -> None:
        """Queue the execution-scoped copy on the NATS owner loop."""
        execution_id = event.get("execution_id")
        if not execution_id:
            return
        try:
            from preloop.services.execution_realtime import stamp_execution_event

            event = stamp_execution_event(event)
            # The stored row was written by _record; flag the live copy so the
            # log persister does not store it a second time.
            payload_bytes = encode_realtime_event_for_nats(
                {**event, PERSISTED_FLAG: True},
                context=f"execution {execution_id}",
            )
        except Exception:  # noqa: BLE001 - realtime is best-effort
            logger.error("Failed to encode gateway activity event")
            return
        if payload_bytes is None:
            return
        publish_realtime(f"flow-updates.{execution_id}", payload_bytes)

    def _build_event(
        self,
        *,
        usage: ApiUsage,
        request_payload: Optional[dict],
        response_payload: Optional[dict],
        suppress_previews: bool = False,
    ) -> dict[str, Any]:
        meta_data = usage.meta_data or {}
        # Only the gateway writes this snapshot. Drop both bodies before any
        # preview, structured tool extraction, storage or realtime fan-out.
        # emit_for_usage separately preserves the required review evidence.
        snapshot = meta_data.get("route_snapshot")
        strict = suppress_previews or (
            isinstance(snapshot, dict)
            and (
                snapshot.get("strict") is True or snapshot.get("private_review") is True
            )
        )
        if strict:
            request_payload = response_payload = None
        response_payload = stored_response(response_payload)
        error_detail = None if strict else meta_data.get("error_detail")
        conversation_preview = self._build_conversation_preview(
            request_payload=request_payload,
            response_payload=response_payload,
        )
        capture_policy = self._build_capture_policy(conversation_preview)
        if strict:
            capture_policy.update(content_capture_enabled=False, content_redacted=True)
        api_key = self.db.get(ApiKey, usage.api_key_id) if usage.api_key_id else None
        managed_agent_id = self._resolve_managed_agent_id(usage=usage, api_key=api_key)
        # Sanitize once, then derive structure from the sanitized bodies: tool
        # arguments and results are content, so this module must never be the
        # path that recovers what the capture policy withheld upstream of it.
        # The stored body is the one full copy of the text, so its strings are
        # as long as a preview message may be. emit_for_usage shortens them for
        # the live event.
        body_chars = max(
            settings.model_gateway_activity_max_body_chars,
            settings.model_gateway_max_preview_chars,
        )
        sanitized_request = self._cap_activity_body(
            self._sanitize_payload(request_payload), max_chars=body_chars
        )
        sanitized_response = self._cap_activity_body(
            self._sanitize_payload(response_payload), max_chars=body_chars
        )
        return {
            "topic": "flow_executions",
            "execution_id": str(usage.flow_execution_id)
            if usage.flow_execution_id
            else None,
            "runtime_session_id": str(usage.runtime_session_id)
            if usage.runtime_session_id
            else None,
            "flow_id": str(usage.flow_id) if usage.flow_id else None,
            "account_id": str(usage.account_id) if usage.account_id else None,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": "model_gateway_call",
            "payload": {
                "api_usage_id": str(usage.id),
                "billing_path": meta_data.get("billing_path"),
                "billing_model_id": meta_data.get("billing_model_id"),
                "billing_model_name": meta_data.get("billing_model_name"),
                "request_id": meta_data.get("request_id"),
                "tools": self._extract_structured_tools(
                    request_payload, response_payload
                ),
                "tools_metadata_truncated": self._tool_metadata_truncated,
                "endpoint": usage.endpoint,
                "endpoint_kind": meta_data.get("endpoint_kind"),
                "method": usage.method,
                "status_code": usage.status_code,
                "outcome": "budget_denied"
                if strict
                and usage.status_code in (403, 429)
                and meta_data.get("budget_denied") is True
                else self._derive_outcome(usage.status_code, error_detail),
                "duration_ms": int((usage.duration or 0) * 1000),
                "first_response_at": meta_data.get("first_response_at"),
                "user_id": str(usage.user_id) if usage.user_id else None,
                "auth_subject_type": usage.auth_subject_type,
                "api_key_id": str(usage.api_key_id) if usage.api_key_id else None,
                "api_key_name": api_key.name if api_key is not None else None,
                "ai_model_id": str(usage.ai_model_id) if usage.ai_model_id else None,
                "model_alias": usage.model_alias,
                "provider_name": usage.provider_name,
                "gateway_provider": meta_data.get("gateway_provider"),
                "requested_model": meta_data.get("requested_model"),
                "upstream_request_id": usage.upstream_request_id,
                "upstream_provider": meta_data.get("upstream_provider"),
                "request_fingerprint": public_request_fingerprint(
                    meta_data.get("request_fingerprint")
                ),
                "gateway_attempt": meta_data.get("gateway_attempt"),
                "is_retry": meta_data.get("is_retry"),
                "retry_of_api_usage_id": meta_data.get("retry_of_api_usage_id"),
                # Shared with the `model_gateway_request_started` event this
                # call announced. Present on rows recorded after the id was
                # threaded through the gateway; absent on older rows, which is
                # what makes "never fabricate completion" possible: a start
                # without a matching id here stays unmatched rather than
                # closing some other request that happened to finish next.
                "gateway_request_id": meta_data.get("gateway_request_id"),
                # Retries the gateway itself made against the provider inside
                # this single request (mid-stream disconnect, 5xx, 429).
                # 0 = the call succeeded first time. Lets the console show
                # "recovered after N retries" instead of only a longer
                # duration, and makes provider flakiness countable.
                "retried": int(meta_data.get("upstream_retries") or 0),
                "finish_reason": meta_data.get("finish_reason"),
                "upstream_parameters": meta_data.get("upstream_parameters"),
                "usage_warnings": meta_data.get("usage_warnings"),
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "estimated_cost": usage.estimated_cost,
                # Prefer authoritative ApiUsage cache columns; fall back to the
                # raw usage_details snapshot for older rows or nested OpenAI
                # shapes still useful in prompt_tokens_details.
                "prompt_tokens_details": (meta_data.get("usage_details") or {}).get(
                    "prompt_tokens_details"
                ),
                "cache_read_input_tokens": (
                    usage.cache_read_tokens
                    if usage.cache_read_tokens is not None
                    else (meta_data.get("usage_details") or {}).get(
                        "cache_read_input_tokens"
                    )
                ),
                "cache_creation_input_tokens": (
                    usage.cache_creation_tokens
                    if usage.cache_creation_tokens is not None
                    else (meta_data.get("usage_details") or {}).get(
                        "cache_creation_input_tokens"
                    )
                ),
                # A cache-MISS count the provider reported outright (today only
                # DeepSeek's prompt_cache_miss_tokens, which litellm drops on the
                # floor). None means "no provider miss count" — consumers must
                # not read that as zero misses.
                "cache_miss_input_tokens_reported": reported_cache_miss_tokens(
                    meta_data
                ),
                "runtime_session_id": str(usage.runtime_session_id)
                if usage.runtime_session_id
                else None,
                "runtime_principal_type": usage.runtime_principal_type,
                "runtime_principal_id": usage.runtime_principal_id,
                "runtime_principal_name": usage.runtime_principal_name,
                "managed_agent_id": managed_agent_id,
                "runtime_principal": {
                    "type": usage.runtime_principal_type,
                    "id": usage.runtime_principal_id,
                    "name": usage.runtime_principal_name,
                },
                "budget": meta_data.get("budget"),
                "error_detail": error_detail,
                "capture_policy": capture_policy,
                "conversation_preview": conversation_preview,
                # Named tool calls and results for this exchange, recovered from
                # the structured wire fields rather than left inside raw text.
                # A session whose gateway history is the only record of what an
                # agent did can still render `terminal · completed · 1.2s`.
                # None when neither body carried tool structure.
                "tool_activity": normalize_tool_activity(
                    request_payload=sanitized_request,
                    response_payload=sanitized_response,
                    capture_content=settings.model_gateway_capture_content,
                    redact_text=self._redact_for_tool_activity,
                ),
                # An upstream once returned 533KB of binary content here. Every
                # string is capped before it enters the payload, so the stored
                # row stays bounded whatever the upstream returned.
                "request": sanitized_request,
                "response": sanitized_response,
            },
        }

    @staticmethod
    def _redact_for_tool_activity(value: str) -> str:
        """Secret redaction for tool arguments and results.

        ``_sanitize_payload`` only rewrites the message-content keys, so a
        bearer token nested inside a tool argument would otherwise reach the
        activity row untouched. Reusing the emitter's patterns here keeps one
        definition of "sensitive" for the whole event.
        """
        redacted, _facts = redact_sensitive_text(value)
        return redacted

    def _resolve_managed_agent_id(
        self, *, usage: ApiUsage, api_key: Optional[ApiKey]
    ) -> Optional[str]:
        context_data = (
            api_key.context_data
            if api_key and isinstance(api_key.context_data, dict)
            else {}
        )
        managed_agent_id = (
            context_data.get("managed_agent_id") if context_data else None
        )
        if managed_agent_id:
            return str(managed_agent_id)
        if not usage.runtime_principal_type or not usage.runtime_principal_id:
            return None
        from preloop.models.crud.managed_agent import crud_managed_agent

        managed_agent = crud_managed_agent.get_by_source(
            self.db,
            account_id=str(usage.account_id),
            session_source_type=usage.runtime_principal_type,
            session_source_id=usage.runtime_principal_id,
        )
        return str(managed_agent.id) if managed_agent is not None else None

    @staticmethod
    def _derive_outcome(status_code: int, error_detail: Optional[str]) -> str:
        # Allowlist denials reuse budget_denied: it is the only denial outcome
        # the transcript, replay, and audit surfaces know how to render.
        # Budget denials are 429 since #1447 (403 before); allowlist denials
        # are policy and stay 403. Mirrors OpenAIGatewayService._audit_outcome.
        detail = (error_detail or "").lower()
        if status_code in (403, 429) and (
            "budget exceeded" in detail
            or "budget enforcement requires pricing information" in detail
            or "limit for hosted model" in detail
            or (
                status_code == 403
                and bool(error_detail)
                and is_model_not_allowed_detail(error_detail)
            )
        ):
            return "budget_denied"
        if status_code >= 400:
            return "error"
        return "success"

    @staticmethod
    def _cap_activity_body(value: Any, max_chars: Optional[int] = None) -> Any:
        """Bound every string of a request or response body for JSONB.

        Args:
            value: The body, or a value from it.
            max_chars: Longest string kept. Defaults to
                ``MODEL_GATEWAY_ACTIVITY_MAX_BODY_CHARS``, the limit for live
                events and tool entries.
        """
        return sanitize_for_jsonb(
            value,
            max_string_chars=max_chars
            or settings.model_gateway_activity_max_body_chars,
        )

    def _sanitize_payload(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, dict):
            sanitized = {}
            for key, item in value.items():
                lowered = key.lower()
                if any(word in lowered for word in ("api_key", "authorization")) or (
                    "token" in lowered and "tokens" not in lowered
                ):
                    sanitized[key] = "***REDACTED***"
                    continue
                if lowered in {
                    "content",
                    "input",
                    "instructions",
                    "output_text",
                    "text",
                    "system",
                }:
                    if isinstance(item, list):
                        sanitized[key] = [self._sanitize_payload(i) for i in item]
                        continue
                    if not settings.model_gateway_capture_content:
                        sanitized[key] = "***REDACTED***"
                        continue
                    # Retain full payload raw length, only do regex sensitive redaction
                    redacted_text, _ = self._redact_sensitive_text(str(item))
                    sanitized[key] = redacted_text
                    continue
                sanitized[key] = self._sanitize_payload(item)
            return sanitized
        if isinstance(value, list):
            return [self._sanitize_payload(item) for item in value]
        if isinstance(value, str):
            return self._truncate_text(value)
        return value

    def _sanitize_text(self, value: Any) -> Any:
        # Note: This is now only used in fallback scenarios.
        if isinstance(value, list):
            return [self._sanitize_payload(item) for item in value]
        text = str(value)
        sanitized_text, _ = self._sanitize_text_with_meta(text)
        return sanitized_text

    def _build_capture_policy(
        self, conversation_preview: dict[str, Any]
    ) -> dict[str, Any]:
        metadata = conversation_preview.get("metadata", {})
        return {
            "content_capture_enabled": settings.model_gateway_capture_content,
            "max_preview_chars": settings.model_gateway_max_preview_chars,
            "sensitive_fields_redacted": True,
            "content_redacted": bool(metadata.get("has_redacted_content")),
            "content_truncated": bool(metadata.get("has_truncated_content")),
            "conversation_preview_available": bool(
                conversation_preview.get("messages")
            ),
        }

    def _extract_structured_tools(
        self, request: Optional[dict], response: Optional[dict]
    ) -> list[dict[str, Any]]:
        """Retain bounded tool identities and policy-sanitized captured content.

        Calls are requests, not evidence that an executor started or succeeded.
        Stable provider call ids link accumulated history and parallel results.
        """
        tools: list[dict[str, Any]] = []
        remaining_bytes = 64 * 1024
        self._tool_metadata_truncated = False

        def add(kind: str, item: dict, source: str) -> None:
            nonlocal remaining_bytes
            if len(tools) >= 256 or remaining_bytes < 1024:
                self._tool_metadata_truncated = True
                return
            call_id = (
                item.get("call_id")
                or item.get("tool_call_id")
                or item.get("tool_use_id")
                or item.get("id")
            )
            function = item.get("function")
            if not isinstance(function, dict):
                function = item
            name = function.get("name") if isinstance(function, dict) else None
            value = (
                function.get("arguments", item.get("input"))
                if kind == "call"
                else item.get("output", item.get("content"))
            )
            import json

            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except (ValueError, TypeError):
                    pass
            original_value = value
            capped_value = self._cap_activity_body(value)
            value = self._sanitize_payload(capped_value)
            key_redacted = value != original_value and "***REDACTED***" in json.dumps(
                value, default=str
            )
            payload_truncated = capped_value != original_value or (
                value != capped_value and not key_redacted
            )
            if not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False, default=str)
            text, meta = self._sanitize_text_with_meta(value)
            entry = {
                "kind": kind,
                "call_id": call_id
                if isinstance(call_id, str) and 0 < len(call_id) <= 256
                else None,
                "name": str(name)[:256] if name else None,
                "source": source,
                "text": text,
                "redacted": meta["redacted"] or key_redacted,
                "truncated": meta["truncated"] or payload_truncated,
                "is_error": item.get("is_error") is True,
            }
            if isinstance(text, str):
                encoded = text.encode("utf-8")
                limit = min(8192, remaining_bytes - 1024)
                if len(encoded) > limit:
                    entry["text"] = encoded[:limit].decode("utf-8", errors="ignore")
                    entry["truncated"] = True
            size = len(json.dumps(entry, ensure_ascii=False).encode("utf-8"))
            if size <= remaining_bytes:
                tools.append(entry)
                remaining_bytes -= size

        def scan(items: Any, source: str, depth: int = 0) -> None:
            if depth > 12:
                self._tool_metadata_truncated = True
                return
            if not isinstance(items, list):
                return
            for item in items[-256:]:
                if len(tools) >= 256 or remaining_bytes < 1024:
                    self._tool_metadata_truncated = True
                    break
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type")
                if item_type in ("function_call", "tool_use"):
                    add("call", item, source)
                elif (
                    item_type in ("function_call_output", "tool_result")
                    or item.get("role") == "tool"
                ):
                    add("result", item, source)
                raw_calls = item.get("tool_calls")
                for call in (raw_calls if isinstance(raw_calls, list) else [])[:128]:
                    if isinstance(call, dict):
                        add("call", call, source)
                scan(item.get("content"), source, depth + 1)

        if isinstance(response, dict):
            scan(response.get("output"), "response")
            scan(response.get("content"), "response")
            raw_choices = response.get("choices")
            for choice in (raw_choices if isinstance(raw_choices, list) else [])[:128]:
                if isinstance(choice, dict):
                    scan([choice.get("message")], "response")
        if isinstance(request, dict):
            scan(request.get("messages"), "request")
            scan(request.get("input"), "request")
        return tools[:256]

    def _build_conversation_preview(
        self,
        *,
        request_payload: Optional[dict],
        response_payload: Optional[dict],
    ) -> dict[str, Any]:
        request_messages = self._extract_request_preview_messages(request_payload)
        response_messages = self._extract_response_preview_messages(response_payload)
        messages = [*request_messages, *response_messages]
        return {
            "messages": messages,
            "metadata": {
                "message_count": len(messages),
                "request_message_count": len(request_messages),
                "response_message_count": len(response_messages),
                "has_redacted_content": any(
                    bool(message.get("redacted")) for message in messages
                ),
                "has_truncated_content": any(
                    bool(message.get("truncated")) for message in messages
                ),
            },
        }

    def _extract_request_preview_messages(
        self, payload: Optional[dict]
    ) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            return []

        messages: list[dict[str, Any]] = []
        if payload.get("instructions") is not None:
            preview_message = self._build_preview_message(
                source="request",
                role="system",
                content=payload.get("instructions"),
            )
            if preview_message:
                messages.append(preview_message)

        if payload.get("system") is not None:
            preview_message = self._build_preview_message(
                source="request",
                role="system",
                content=payload.get("system"),
            )
            if preview_message:
                messages.append(preview_message)

        raw_input = payload.get("input")
        if isinstance(raw_input, str):
            preview_message = self._build_preview_message(
                source="request",
                role="user",
                content=raw_input,
            )
            if preview_message:
                messages.append(preview_message)
        elif isinstance(raw_input, list):
            messages.extend(
                self._extract_preview_messages_from_items(raw_input, "request")
            )

        raw_messages = payload.get("messages")
        if isinstance(raw_messages, list):
            messages.extend(
                self._extract_preview_messages_from_items(raw_messages, "request")
            )

        return messages

    def _extract_response_preview_messages(
        self, payload: Optional[dict]
    ) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            return []

        messages: list[dict[str, Any]] = []
        raw_output = payload.get("output")
        if isinstance(raw_output, list):
            messages.extend(
                self._extract_preview_messages_from_items(raw_output, "response")
            )

        choices = payload.get("choices")
        if isinstance(choices, list):
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                message = choice.get("message")
                if not isinstance(message, dict):
                    continue
                preview_message = self._build_preview_message(
                    source="response",
                    role=str(message.get("role") or "assistant"),
                    content=message.get("content"),
                )
                if preview_message:
                    messages.append(preview_message)

        if isinstance(payload.get("content"), list):
            preview_message = self._build_preview_message(
                source="response",
                role=str(payload.get("role") or "assistant"),
                content=payload.get("content"),
            )
            if preview_message:
                messages.append(preview_message)

        if not messages and payload.get("output_text") is not None:
            preview_message = self._build_preview_message(
                source="response",
                role="assistant",
                content=payload.get("output_text"),
            )
            if preview_message:
                messages.append(preview_message)

        return messages

    def _extract_preview_messages_from_items(
        self, items: list[Any], source: str
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            preview_message = self._build_preview_message(
                source=source,
                role=str(
                    item.get("role")
                    or ("assistant" if source == "response" else "user")
                ),
                content=item.get("content", item),
            )
            if preview_message:
                call_ids = []
                direct_id = item.get("tool_call_id") or item.get("call_id")
                if direct_id:
                    if isinstance(direct_id, str) and len(direct_id) <= 256:
                        call_ids.append(direct_id)
                content = item.get("content")
                if isinstance(content, list):
                    for block in content:
                        if (
                            isinstance(block, dict)
                            and block.get("type") == "tool_result"
                            and block.get("tool_use_id")
                        ):
                            identity = block["tool_use_id"]
                            if isinstance(identity, str) and len(identity) <= 256:
                                call_ids.append(identity)
                if call_ids:
                    preview_message["tool_call_ids"] = call_ids[:128]
                messages.append(preview_message)
        return messages

    def _build_preview_message(
        self, *, source: str, role: str, content: Any
    ) -> Optional[dict[str, Any]]:
        text = self._content_to_preview_text(content).strip()
        if not text:
            return None

        sanitized_text, metadata = self._sanitize_text_with_meta(text)
        return {
            "source": source,
            "role": role,
            "text": sanitized_text if isinstance(sanitized_text, str) else None,
            "redacted": metadata["redacted"],
            "truncated": metadata["truncated"],
            "original_length": metadata["length"],
        }

    def _content_to_preview_text(self, content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            fragments = [
                self._content_to_preview_text(item)
                for item in content
                if self._content_to_preview_text(item)
            ]
            return "\n".join(fragments)
        if isinstance(content, dict):
            content_type = str(content.get("type") or "")
            if content_type in _TEXT_CONTENT_TYPES and content.get("text") is not None:
                return str(content.get("text"))
            if content.get("content") is not None:
                return self._content_to_preview_text(content.get("content"))
            if content.get("text") is not None:
                return str(content.get("text"))
            return ""
        return str(content)

    def _sanitize_text_with_meta(self, text: str) -> tuple[Any, dict[str, Any]]:
        if settings.model_gateway_capture_content:
            redacted_text, redacted = self._redact_sensitive_text(text)
            truncated_text, truncated = self._truncate_text_with_meta(redacted_text)
            return truncated_text, {
                "redacted": redacted,
                "truncated": truncated,
                "length": len(text),
            }
        return {"redacted": True, "length": len(text)}, {
            "redacted": True,
            "truncated": False,
            "length": len(text),
        }

    @staticmethod
    def _truncate_text(value: str) -> str:
        return ModelGatewayEventEmitter._truncate_text_with_meta(value)[0]

    @staticmethod
    def _redact_sensitive_text(value: str) -> tuple[str, bool]:
        """Return masked text and whether any rule replaced a span."""
        redacted, facts = redact_sensitive_text(value)
        return redacted, bool(facts)

    @staticmethod
    def _truncate_text_with_meta(value: str) -> tuple[str, bool]:
        if len(value) <= settings.model_gateway_max_preview_chars:
            return value, False
        return value[
            : settings.model_gateway_max_preview_chars
        ] + "... [truncated]", True
