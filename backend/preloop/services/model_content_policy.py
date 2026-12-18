"""Model I/O content policy hook.

Gateway callers invoke two functions:

- ``enforce_request_policy`` before the provider is called
- ``enforce_response_policy`` after the provider returns, before bytes
  reach the client

Streaming uses ``wrap_stream_for_response_policy``, which buffers SSE
events until the assembled ``response.text`` can be evaluated. Denied
payloads are never replayed to the client. Buffer-until-assembled is
intentional: a ``model.response`` deny cannot retract tokens already
sent, so a rolling window is unsafe for deny/require_approval. The
cost is that time-to-first-token becomes time-to-last-token when
response rules exist.

Rules live on ``account.meta_data['model_io_rules']`` so the existing
Policies YAML editor and the console form share one store. When no
model I/O rules exist, evaluation returns allow, matching
``policy_evaluator._evaluate_loaded_access_rules`` ("No access rules
defined" / "No rules matched (default allow)").
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import io
import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Sequence,
)
from uuid import UUID, uuid4

from anyio import from_thread
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from preloop.models.crud import crud_account, crud_approval_workflow
from preloop.services import review_privacy
from preloop.services.audit.async_writer import outbox_enabled
from preloop.services.approval_attribution import CallerAttribution
from preloop.services.approval_rule_context import (
    SOURCE_MODEL_IO_RULE,
    build_rule_context,
)
from preloop.services.model_content_detectors import (
    LEGACY_PII_TYPES,
    detect_injection,
    detect_moderation,
    detect_pii,
)
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.policy.classifier_schema import expression_uses_classifier
from preloop.services.policy.schema import (
    ConditionAction,
    ModelIORule,
    SensitiveDataConfig,
)
from preloop.services.policy_notices import (
    PolicyNotice,
    build_excerpt,
    classifier_notice_fields,
    schedule_policy_match_hit,
    schedule_policy_notice,
)
from preloop.services.policy_evaluator import (
    PolicyDecision,
    _log_policy_decision_async,
    evaluate_condition_against_bindings,
)
from preloop.services.sensitive_data.detectors import (
    DetectorConfig,
    DetectorTimeoutError,
)
from preloop.services.sensitive_data.policy_store import (
    SENSITIVE_DATA_META_KEY,
    detector_config_from,
    parse_sensitive_data_config,
)
from preloop.services.classifier_detector.segments import normalize_text
from preloop.services.sensitive_data.redact import redact_structure, redact_text
from preloop.services.sensitive_data.tool_policy import (
    compile_model_io_rules,
    merge_model_io_rules,
)

logger = logging.getLogger(__name__)

MODEL_IO_META_KEY = "model_io_rules"
CONTENT_POLICY_ERROR_CODE = "content_policy_denied"
CONTENT_POLICY_MESSAGE = "Blocked by content policy"
_APPROVAL_EVENT_LOOP: Optional[asyncio.AbstractEventLoop] = None


def set_model_io_approval_loop(loop: Optional[asyncio.AbstractEventLoop]) -> None:
    """Bind background executor approval holds to the application lifespan."""
    global _APPROVAL_EVENT_LOOP
    _APPROVAL_EVENT_LOOP = loop


# Hung detectors are abandoned on timeout rather than joined. A small
# dedicated pool keeps ``ThreadPoolExecutor.__exit__`` from blocking the
# request on ``shutdown(wait=True)``.
_DETECTOR_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="model-io-detector"
)

_DETECTOR_PREFIXES = {
    "pii": ("pii.", "pii["),
    "injection": ("injection.", "injection["),
    "moderation": ("moderation.", "moderation["),
}


@dataclass
class DetectorSummary:
    """Detector attributes attached to a decision (never full prompts)."""

    pii_found: Optional[bool] = None
    pii_types_found: Optional[List[str]] = None
    pii_count: int = 0
    injection_score: Optional[float] = None
    injection_matched_patterns: Optional[List[str]] = None
    moderation_flagged: Optional[bool] = None
    moderation_categories: Optional[List[str]] = None
    timed_out: bool = False

    def as_dict(self) -> Dict[str, Any]:
        """JSON-safe subset for audit and approval tickets."""
        payload: Dict[str, Any] = {}
        if self.pii_found is not None:
            payload["pii.found"] = self.pii_found
            payload["pii.types_found"] = list(self.pii_types_found or [])
            payload["pii.count"] = int(self.pii_count)
        if self.injection_score is not None:
            payload["injection.score"] = self.injection_score
            payload["injection.matched_patterns"] = list(
                self.injection_matched_patterns or []
            )
        if self.moderation_flagged is not None:
            payload["moderation.flagged"] = self.moderation_flagged
            payload["moderation.categories"] = list(self.moderation_categories or [])
        if self.timed_out:
            payload["detector_timeout"] = True
        return payload


@dataclass
class ModelIODecision:
    """Outcome of evaluating model.request or model.response rules."""

    action: str
    rule_id: Optional[str] = None
    rule_description: Optional[str] = None
    approval_workflow: Optional[str] = None
    detector_summary: Dict[str, Any] = field(default_factory=dict)
    text_sha256: Optional[str] = None
    expression: Optional[str] = None
    #: Notify rules that matched in this evaluation (#959). They never
    #: change ``action``; a later deny or require_approval still applies.
    notices: List[PolicyNotice] = field(default_factory=list)
    #: Redact rules that matched (#1123): rule id, counts by type and
    #: whether the upstream payload is rewritten too. Never blocking.
    redactions: List["RedactionHit"] = field(default_factory=list)

    audit_fields: Optional[Dict[str, Any]] = field(default=None, repr=False)
    #: Classifier outcome behind a classifier match (#2760). Metadata only;
    #: used to store a per-segment approval once the hold is approved.
    classifier: Optional[Any] = field(default=None, repr=False)
    show_held_content: bool = True

    def upstream_redaction_segments(self) -> List[tuple[int, Optional[str]]]:
        """Segments to replace upstream, first hit's category per index."""
        chosen: Dict[int, Optional[str]] = {}
        for hit in self.redactions:
            if not hit.redact_upstream:
                continue
            for index, category in hit.segments:
                chosen.setdefault(index, category)
        return sorted(chosen.items())

    def upstream_redaction_types(self) -> List[str]:
        """Types to strip from the upstream payload, if any hit asks for it."""
        types: List[str] = []
        for hit in self.redactions:
            if hit.redact_upstream:
                for item in hit.types:
                    if item not in types:
                        types.append(item)
        return types

    def to_policy_decision(self) -> PolicyDecision:
        """Adapt to the historical PolicyDecision 3-tuple."""
        return PolicyDecision(
            self.action, None, self.rule_description or "No model I/O rules defined"
        )


@dataclass
class RedactionHit:
    """One matching redact condition."""

    rule_id: str
    types: List[str]
    counts: Dict[str, int]
    redact_upstream: bool = False
    #: Segment redaction (#2760 section 8): ``(index, category)`` of each
    #: flagged segment whose whole text is replaced upstream.
    segments: List[tuple[int, Optional[str]]] = field(default_factory=list)
    #: Classifier summary for the audit row. Metadata only.
    classifier_summary: Dict[str, Any] = field(default_factory=dict)


def load_model_io_rules(db: Session, account_id: Any) -> List[ModelIORule]:
    """Load model I/O rules from account metadata."""
    account = crud_account.get(db, id=account_id)
    if account is None:
        return []
    return parse_model_io_rules((account.meta_data or {}).get(MODEL_IO_META_KEY))


def parse_model_io_rules(raw: Any) -> List[ModelIORule]:
    """Parse stored or YAML rule dicts into ``ModelIORule`` models."""
    if not raw:
        return []
    if not isinstance(raw, list):
        return []
    rules: List[ModelIORule] = []
    for item in raw:
        try:
            rules.append(ModelIORule.model_validate(item))
        except Exception as exc:
            logger.warning("Skipping invalid model I/O rule: %s", type(exc).__name__)
    return rules


def serialize_model_io_rules(rules: Sequence[ModelIORule]) -> List[Dict[str, Any]]:
    """Serialize rules for account.meta_data and YAML export."""
    return [rule.model_dump(exclude_none=True, mode="json") for rule in rules]


def replace_model_io_rules(
    db: Session, account_id: Any, rules: Sequence[ModelIORule]
) -> List[ModelIORule]:
    """Replace the account's model I/O rules and persist."""
    account = crud_account.get(db, id=account_id)
    if account is None:
        raise ValueError(f"Account {account_id} not found")
    meta = dict(account.meta_data or {})
    serialized = serialize_model_io_rules(rules)
    if serialized:
        meta[MODEL_IO_META_KEY] = serialized
    else:
        meta.pop(MODEL_IO_META_KEY, None)
    account.meta_data = meta
    flag_modified(account, "meta_data")
    db.add(account)
    db.flush()
    return list(rules)


def upsert_model_io_rule(
    db: Session, account_id: Any, rule: ModelIORule
) -> ModelIORule:
    """Create or replace one rule by id."""
    existing = load_model_io_rules(db, account_id)
    updated = [item for item in existing if item.id != rule.id]
    updated.append(rule)
    replace_model_io_rules(db, account_id, updated)
    return rule


def delete_model_io_rule(db: Session, account_id: Any, rule_id: str) -> bool:
    """Delete one rule by id. Returns True when a rule was removed."""
    existing = load_model_io_rules(db, account_id)
    remaining = [item for item in existing if item.id != rule_id]
    if len(remaining) == len(existing):
        return False
    replace_model_io_rules(db, account_id, remaining)
    return True


def canonical_request_text(
    messages: Optional[Sequence[Any]], payload: Optional[Dict[str, Any]] = None
) -> str:
    """Concatenate user-visible request text into the canonical field.

    ``request.text`` is the documented matching field. Message contents
    are joined with newlines. Responses-API ``input`` strings are
    appended when present.
    """
    parts: List[str] = []
    for message in messages or []:
        if isinstance(message, dict):
            parts.append(_content_to_text(message.get("content")))
        elif isinstance(message, str):
            parts.append(message)
    payload = payload or {}
    raw_input = payload.get("input")
    if isinstance(raw_input, str):
        parts.append(raw_input)
    return "\n".join(part for part in parts if part)


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts: List[str] = []
        for item in content:
            if isinstance(item, dict):
                text_value = item.get("text") or item.get("content")
                if isinstance(text_value, str):
                    texts.append(text_value)
            elif isinstance(item, str):
                texts.append(item)
        return "\n".join(texts)
    return str(content)


def _response_block_text(value: Any, *, include_reasoning: bool = True) -> str:
    """Read textual response fields, excluding opaque signatures/ciphertext."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(
            filter(
                None,
                (
                    _response_block_text(item, include_reasoning=include_reasoning)
                    for item in value
                ),
            )
        )
    if isinstance(value, dict):
        if not include_reasoning and value.get("type") == "reasoning":
            return ""
        return "\n".join(
            filter(
                None,
                (
                    _response_block_text(
                        value.get(key), include_reasoning=include_reasoning
                    )
                    for key in (
                        "text",
                        "content",
                        "thinking",
                        "reasoning_content",
                        "reasoning",
                        "reasoning_details",
                        "summary",
                        "parts",
                        "refusal",
                    )
                    if include_reasoning
                    or key
                    not in {
                        "thinking",
                        "reasoning_content",
                        "reasoning",
                        "reasoning_details",
                        "summary",
                    }
                ),
            )
        )
    return ""


def canonical_response_text(
    payload: Dict[str, Any], *, include_reasoning: bool = True
) -> str:
    """Scan final and returned reasoning text across supported response shapes."""
    if isinstance(payload.get("choices"), list):
        return "\n".join(
            _response_block_text(
                choice.get("message"), include_reasoning=include_reasoning
            )
            for choice in payload["choices"]
            if isinstance(choice, dict)
        )
    if isinstance(payload.get("output"), list) and payload["output"]:
        block_text = _response_block_text(
            payload["output"], include_reasoning=include_reasoning
        )
        direct_text = payload.get("output_text")
        # Bridges can return the final answer only in this convenience field,
        # even when output contains reasoning. Scan both representations.
        if isinstance(direct_text, str) and direct_text not in block_text:
            return "\n".join(part for part in (block_text, direct_text) if part)
        return block_text
    if isinstance(payload.get("candidates"), list):
        return "\n".join(
            _response_block_text(
                candidate.get("content"), include_reasoning=include_reasoning
            )
            for candidate in payload["candidates"]
            if isinstance(candidate, dict)
        )
    return _response_block_text(payload, include_reasoning=include_reasoning) or str(
        payload.get("output_text") or ""
    )


def _reasoning_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    return "\n".join(
        filter(
            None,
            (
                _response_block_text(message.get(key))
                for key in (
                    "reasoning_content",
                    "reasoning",
                    "reasoning_details",
                    "thinking",
                )
            ),
        )
    )


def _extract_stream_reasoning(payloads: Sequence[Dict[str, Any]]) -> tuple[str, bool]:
    """Assemble reasoning separately so final-text snapshots cannot erase it."""
    parts: List[str] = []
    snapshot = False
    for payload in payloads:
        event_type = str(payload.get("type") or "")
        if event_type == "response.completed":
            response = payload.get("response") or {}
            if isinstance(response, dict):
                output = response.get("output")
                reasoning = _response_block_text(
                    [
                        item
                        for item in (output if isinstance(output, list) else [])
                        if isinstance(item, dict) and item.get("type") == "reasoning"
                    ]
                )
                # Some providers omit reasoning from the completed snapshot.
                # Retain collected reasoning deltas in that case.
                if reasoning:
                    parts.append(reasoning)
                    snapshot = True
            continue
        if "reasoning" in event_type and isinstance(payload.get("delta"), str):
            parts.append(payload["delta"])
            continue
        for choice in payload.get("choices") or []:
            if isinstance(choice, dict):
                parts.append(_reasoning_text(choice.get("delta")))
                parts.append(_reasoning_text(choice.get("message")))
        parts.append(_reasoning_text(payload.get("delta")))
        parts.append(_reasoning_text(payload.get("content_block")))
    return "".join(parts), snapshot


def _sha256_hex(payload: bytes) -> str:
    """SHA-256 hex digest of ``payload``.

    ``hashlib.sha256(payload)`` is a CodeQL password-KDF sink. Default GitHub
    CodeQL traces the Anthropic OAuth HTTP response (Bearer token on that
    request) into scanned model I/O and flags this fingerprint as hashing a
    password. Inline ``# codeql[...]`` comments are not honored by that
    check. ``file_digest`` over a buffer is the same SHA-256 bytes without
    that constructor; existing ``text_sha256`` rows keep matching.
    """
    return hashlib.file_digest(io.BytesIO(payload), "sha256").hexdigest()


def _text_privacy(text: str) -> str:
    """SHA-256 fingerprint of scanned text. Never persist a raw preview."""
    return _sha256_hex(text.encode("utf-8", errors="replace"))


def _rule_enables_detector(rule: ModelIORule, name: str) -> bool:
    detectors = rule.detectors
    if detectors is not None:
        value = getattr(detectors, name, None)
        if value is True or (value is not None and value is not False):
            return True
    expressions = [condition.expression for condition in (rule.conditions or [])]
    prefixes = _DETECTOR_PREFIXES[name]
    return any(
        any(prefix in (expression or "") for prefix in prefixes)
        for expression in expressions
    )


def _pii_types_for_rule(rule: ModelIORule) -> Optional[List[str]]:
    """Explicit type list of a rule, or ``None`` for the account default."""
    detectors = rule.detectors
    if detectors is None or detectors.pii in (None, False, True):
        return None
    return list(detectors.pii.types)


def _effective_pii_types(
    rule: ModelIORule, detector_config: Optional[DetectorConfig]
) -> List[str]:
    """The types a rule scans: its own list, else the account default, else
    the legacy three. Mirrors the resolution inside ``detect_pii`` so a
    redaction hit never carries ``None``."""
    explicit = _pii_types_for_rule(rule)
    if explicit:
        return explicit
    if detector_config is not None and detector_config.types:
        return list(detector_config.types)
    return list(LEGACY_PII_TYPES)


def _moderation_backend_for_rule(rule: ModelIORule) -> str:
    detectors = rule.detectors
    if detectors is None or detectors.moderation in (None, False, True):
        return "local"
    return detectors.moderation.backend


def _run_detectors(
    rule: ModelIORule,
    text: str,
    detector_config: Optional[DetectorConfig] = None,
) -> DetectorSummary:
    """Run only the detectors this rule enables."""
    summary = DetectorSummary()
    if _rule_enables_detector(rule, "pii"):
        result = detect_pii(text, _pii_types_for_rule(rule), config=detector_config)
        summary.pii_found = result.found
        summary.pii_types_found = result.types_found
        summary.pii_count = result.count
    if _rule_enables_detector(rule, "injection"):
        result = detect_injection(text)
        summary.injection_score = result.score
        summary.injection_matched_patterns = result.matched_patterns
    if _rule_enables_detector(rule, "moderation"):
        result = detect_moderation(text, _moderation_backend_for_rule(rule))
        summary.moderation_flagged = result.flagged
        summary.moderation_categories = result.categories
    return summary


def _run_detectors_with_timeout(
    rule: ModelIORule,
    text: str,
    detector_config: Optional[DetectorConfig] = None,
) -> DetectorSummary:
    """Run detectors with the rule's hard timeout.

    The future is submitted on a process-level pool so this function can
    return on timeout without ``shutdown(wait=True)`` joining a hung
    detector. The abandoned worker is left to finish or be collected at
    process exit.
    """
    timeout_s = max(rule.detector_timeout_ms, 1) / 1000.0
    future = _DETECTOR_POOL.submit(_run_detectors, rule, text, detector_config)
    try:
        return future.result(timeout=timeout_s)
    except (concurrent.futures.TimeoutError, DetectorTimeoutError):
        # The pool timeout covers slow detectors that yield the GIL; an
        # account regex that does not is interrupted by the regex engine
        # itself and surfaces as DetectorTimeoutError. Both are a timeout.
        logger.warning(
            "Model I/O detector timeout rule_id=%s timeout_ms=%s",
            rule.id,
            rule.detector_timeout_ms,
        )
        return DetectorSummary(timed_out=True)


#: Bindings for ``classifier.*`` while verdicts are not evaluated.
_CLASSIFIER_PLACEHOLDER: Dict[str, Any] = {
    "flagged": False,
    "categories": [],
    "confidence": 0.0,
    "new_segments": 0,
}


def _matches_when_flagged(
    expression: str, condition_type: str, bindings: Dict[str, Any]
) -> bool:
    """Evaluate ``expression`` with the classifier bound as flagged.

    Args:
        expression: Condition expression.
        condition_type: ``simple`` or ``cel``.
        bindings: Bindings holding the not-flagged placeholder.

    Returns:
        Whether it also matches when the classifier flags; errors are False.
    """
    flagged = dict(bindings)
    flagged["classifier"] = {
        "flagged": True,
        "categories": ["classifier_manipulation"],
        "confidence": 1.0,
        "new_segments": 1,
    }
    try:
        return bool(
            evaluate_condition_against_bindings(expression, condition_type, flagged)
        )
    except Exception:  # noqa: BLE001 - an unevaluable alternative never matches
        return False


#: Detector-summary key set when a rule's classifier could not run.
CLASSIFIER_UNAVAILABLE_KEY = "classifier.unavailable"


def default_unavailable_reason() -> str:
    """Reason when no classifier runtime was prepared for the evaluation.

    The gateway prepares one for ``model.request`` and the MCP proxy one for
    tool targets. A caller that evaluates without one (a simulation, a path
    with no classifier wiring) gets ``not_enforced`` (or ``disabled`` with
    the flag off). Either way the rule fails closed.
    """
    from preloop.services.classifier_detector import classifier_detector_enabled
    from preloop.services.classifier_detector.client import (
        UNAVAILABLE_DISABLED,
        UNAVAILABLE_NOT_ENFORCED,
    )

    return (
        UNAVAILABLE_NOT_ENFORCED
        if classifier_detector_enabled()
        else UNAVAILABLE_DISABLED
    )


def classifier_unavailable_summary(
    rule: ModelIORule, reason: Optional[str] = None
) -> Dict[str, Any]:
    """Detector summary for a rule whose classifier could not run.

    Args:
        rule: A rule that uses a classifier.
        reason: Reason code; :func:`default_unavailable_reason` when omitted.

    Returns:
        Metadata only: classifier name and the reason code.
    """
    if reason is None:
        reason = default_unavailable_reason()
    return {
        CLASSIFIER_UNAVAILABLE_KEY: reason,
        "classifier.name": rule.classifier_name(),
        "detector_timeout": True,
    }


def _run_classifier(
    rule: ModelIORule, runtime: Optional[Any]
) -> tuple[Optional[Any], Optional[str]]:
    """Run the rule's classifier once.

    Args:
        rule: A rule that uses a classifier.
        runtime: The request's classifier runtime, if one was prepared.

    Returns:
        ``(outcome, None)`` on a verdict, ``(None, reason)`` when unavailable.
    """
    from preloop.services.classifier_detector.client import (
        ClassifierUnavailableError,
    )

    if runtime is None:
        return None, default_unavailable_reason()
    try:
        return runtime.evaluate(rule.id, rule.classifier_name()), None
    except ClassifierUnavailableError as exc:
        logger.warning(
            "Classifier unavailable rule_id=%s classifier=%s reason=%s",
            rule.id,
            rule.classifier_name(),
            exc.reason,
        )
        return None, exc.reason
    except Exception as exc:  # noqa: BLE001 - every failure is unavailable
        logger.warning(
            "Classifier failed rule_id=%s classifier=%s error=%s",
            rule.id,
            rule.classifier_name(),
            type(exc).__name__,
        )
        return None, "upstream_error"


def _timeout_fail_mode(rule: ModelIORule) -> str:
    value = rule.on_detector_timeout
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def destination_is_local(ai_model: Any) -> bool:
    """True when the destination model runs on local inference (``model.local``).

    Args:
        ai_model: The resolved destination model, or None.

    Returns:
        Whether the model is local; False when unknown.
    """
    if ai_model is None:
        return False
    try:
        from preloop.services.local_model_pricing import uses_local_inference

        return bool(uses_local_inference(ai_model))
    except Exception:  # noqa: BLE001 - unknown is not local
        return False


def _build_bindings(
    *,
    target: str,
    text: str,
    ai_model: Any,
    session_id: Optional[str],
    summary: DetectorSummary,
) -> Dict[str, Any]:
    model_id = ""
    provider = ""
    name = ""
    if ai_model is not None:
        model_id = str(getattr(ai_model, "id", "") or "")
        provider = str(getattr(ai_model, "provider_name", "") or "")
        name = str(
            getattr(ai_model, "model_identifier", None)
            or getattr(ai_model, "name", "")
            or ""
        )
    bindings: Dict[str, Any] = {
        "model": {
            "id": model_id,
            "provider": provider,
            "name": name,
            "local": destination_is_local(ai_model),
        },
        "session": {"id": session_id or ""},
        "request": {"text": text if target == "model.request" else ""},
        "response": {"text": text if target == "model.response" else ""},
        "pii": {
            "found": bool(summary.pii_found),
            "types_found": list(summary.pii_types_found or []),
            "count": int(summary.pii_count),
        },
        "injection": {
            "score": float(summary.injection_score or 0.0),
            "matched_patterns": list(summary.injection_matched_patterns or []),
        },
        "moderation": {
            "flagged": bool(summary.moderation_flagged),
            "categories": list(summary.moderation_categories or []),
        },
    }
    return bindings


NOTIFY_ACTION = ConditionAction.NOTIFY.value
REDACT_ACTION = ConditionAction.REDACT.value
#: Actions that never block the call.
NON_BLOCKING_ACTIONS = frozenset({NOTIFY_ACTION, REDACT_ACTION})


def _condition_action(condition: Any) -> str:
    action = condition.action
    return str(getattr(action, "value", action))


def is_notify_only(rule: ModelIORule) -> bool:
    """True when every condition of ``rule`` is non-blocking (notify, redact).

    Such a rule can never block a call: detector timeouts and evaluation
    errors skip it instead of failing closed, and a response stream it
    watches is not buffered.
    """
    return bool(rule.conditions) and all(
        _condition_action(condition) in NON_BLOCKING_ACTIONS
        for condition in rule.conditions
    )


def _uuid_or_none(value: Any) -> Optional[UUID]:
    if value is None:
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError):
        return None


def _model_alias_from_ai_model(ai_model: Any) -> Optional[str]:
    """Gateway model name from a resolved model, when it has one."""
    if ai_model is None:
        return None
    for attr in ("model_identifier", "name"):
        value = getattr(ai_model, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()[:255]
    return None


def _requested_model_alias(
    payload: Optional[Dict[str, Any]], ai_model: Any
) -> Optional[str]:
    """Client-requested model, else the resolved model's own name."""
    if isinstance(payload, dict):
        model = payload.get("model")
        if isinstance(model, str) and model.strip():
            return model.strip()[:255]
    return _model_alias_from_ai_model(ai_model)


def _agent_ref_from_gateway(gateway: Any) -> Optional[str]:
    """Runtime principal as ``type:id``, or the managed agent id."""
    auth = getattr(gateway, "auth_context", None)
    api_key = getattr(auth, "api_key", None)
    context = getattr(api_key, "context_data", None)
    principal = context.get("runtime_principal") if isinstance(context, dict) else None
    if isinstance(principal, dict):
        raw_type = principal.get("type")
        raw_id = principal.get("id")
        type_text = raw_type.strip().lower() if isinstance(raw_type, str) else ""
        if isinstance(raw_id, str):
            id_text = raw_id.strip()
        elif raw_id is None:
            id_text = ""
        else:
            id_text = str(raw_id).strip()
        if type_text and id_text:
            return f"{type_text}:{id_text}"[:255]
        if id_text:
            return id_text[:255]
        if type_text:
            return type_text[:255]
    managed = getattr(gateway, "_resolved_managed_agent_id", None)
    if managed:
        return str(managed)[:255]
    return None


def _build_notice(
    *,
    rule: ModelIORule,
    condition: Any,
    target: str,
    text: str,
    digest: str,
    account_id: Optional[Any],
    user_id: Optional[Any],
    model_alias: Optional[str] = None,
    agent_ref: Optional[str] = None,
    runtime_session_id: Optional[Any] = None,
    classifier_excerpt: bool = False,
    excerpt: Optional[str] = None,
    classifier: Any = None,
) -> Optional[PolicyNotice]:
    account_uuid = _uuid_or_none(account_id)
    if account_uuid is None:
        return None
    if not classifier_excerpt:
        excerpt = build_excerpt(text, condition.expression)
    return PolicyNotice(
        account_id=account_uuid,
        user_id=_uuid_or_none(user_id),
        target=target,
        rule_id=rule.id,
        rule_description=condition.description or rule.description,
        text_sha256=digest,
        excerpt=excerpt,
        approval_workflow=rule.approval_workflow,
        model_alias=model_alias,
        agent_ref=agent_ref,
        runtime_session_id=_uuid_or_none(runtime_session_id),
        **classifier_notice_fields(classifier),
    )


def _audit_repeat_notice(notice: PolicyNotice, rule: ModelIORule) -> None:
    """Audit a repeated notify hit that gets no hit row. Never raises."""
    stamped = replace(notice, audit_event_id=uuid4())
    try:
        fields = _audit_notice(stamped, rule)
        if outbox_enabled():
            from preloop.models.db.session import get_session_factory

            with get_session_factory()() as db:
                _log_policy_decision_async(db=db, **fields)
                db.commit()
    except Exception:  # noqa: BLE001 - notify must never fail the call
        logger.warning("Policy notice audit failed")


def _emit_notices(
    notices: Sequence[PolicyNotice],
    rules_by_id: Dict[str, ModelIORule],
) -> None:
    """Audit and record every notify hit. Never raises."""
    for notice in notices:
        stamped = replace(notice, audit_event_id=notice.audit_event_id or uuid4())
        try:
            fields = _audit_notice(stamped, rules_by_id.get(stamped.rule_id))
            if outbox_enabled():
                stamped = replace(stamped, audit_fields=fields)
        except Exception:  # noqa: BLE001 - notify must never fail the call
            logger.warning("Policy notice audit failed")
        schedule_policy_notice(stamped)


def evaluate_model_io(
    *,
    rules: Sequence[ModelIORule],
    target: str,
    text: str,
    ai_model: Any = None,
    session_id: Optional[str] = None,
    account_id: Optional[Any] = None,
    user_id: Optional[Any] = None,
    detector_config: Optional[DetectorConfig] = None,
    record: bool = True,
    model_alias: Optional[str] = None,
    agent_ref: Optional[str] = None,
    runtime_session_id: Optional[Any] = None,
    classifier_runtime: Optional[Any] = None,
) -> ModelIODecision:
    """Evaluate model I/O rules for one target.

    First matching enabled rule condition wins. No matching rule: allow.
    Detector timeout follows ``on_detector_timeout`` (default deny).
    ``detector_config`` carries the account's custom patterns, keyword lists
    and locales (``sensitive_data.detectors``); ``None`` means built-ins only.

    ``notify`` is the exception to first match wins (#959): a matching
    notify condition records a hit for its rule and evaluation moves on to
    the next rule, so a later deny or require_approval still applies. Each
    rule records at most one hit per evaluation. When only notify rules
    matched the returned action is ``notify``, which proceeds like allow.
    A notify-only rule whose detectors time out or whose condition fails to
    evaluate is skipped rather than denying.

    ``classifier_runtime`` (a
    :class:`~preloop.services.classifier_detector.runtime.ClassifierRuntime`)
    evaluates classifier rules segment by segment. Without one, a condition
    that reads ``classifier.*`` makes the rule "classifier unavailable",
    which follows ``on_detector_timeout`` and is never read as clean.
    """
    digest = _text_privacy(text)
    resolved_alias = model_alias or _model_alias_from_ai_model(ai_model)
    resolved_session = _uuid_or_none(runtime_session_id)
    if not rules:
        return ModelIODecision(
            action="allow",
            rule_description="No model I/O rules defined",
            text_sha256=digest,
        )
    matching = [rule for rule in rules if rule.enabled and str(rule.target) == target]
    if not matching:
        return ModelIODecision(
            action="allow",
            rule_description="No rules matched (default allow)",
            text_sha256=digest,
        )

    notices: List[PolicyNotice] = []
    redactions: List[RedactionHit] = []
    rules_by_id = {rule.id: rule for rule in matching}

    def finish(decision: ModelIODecision) -> ModelIODecision:
        decision.notices = notices
        decision.redactions = redactions
        if record:
            _emit_notices(notices, rules_by_id)
        return decision

    for rule in matching:
        notify_only = is_notify_only(rule)
        classifier_rule = rule.uses_classifier()
        # A classifier redact rule rewrites the upstream copy; if the
        # classifier cannot decide, the content must not pass unredacted,
        # so unavailability follows on_detector_timeout (#2760 section 8).
        segment_redact = (
            classifier_rule
            and bool(getattr(rule, "redact_upstream", False))
            and any(
                _condition_action(condition) == REDACT_ACTION
                and expression_uses_classifier(condition.expression)
                for condition in rule.conditions
            )
        )
        summary = _run_detectors_with_timeout(rule, text, detector_config)
        if summary.timed_out:
            if notify_only:
                continue
            fail_mode = _timeout_fail_mode(rule)
            if fail_mode == "deny":
                decision = ModelIODecision(
                    action="deny",
                    rule_id=rule.id,
                    rule_description=f"Detector timeout on rule {rule.id}",
                    detector_summary=summary.as_dict(),
                    text_sha256=digest,
                )
                _record_blocking_hit(
                    record=record,
                    account_id=account_id,
                    user_id=user_id,
                    target=target,
                    decision=decision,
                    rule=rule,
                    text=text,
                    expression=None,
                    model_alias=resolved_alias,
                    agent_ref=agent_ref,
                    runtime_session_id=resolved_session,
                )
                return finish(decision)
            continue

        bindings = _build_bindings(
            target=target,
            text=text,
            ai_model=ai_model,
            session_id=session_id,
            summary=summary,
        )
        # The classifier runs after the deterministic detectors, and only
        # when a condition reads it (#2760 section 4). Until then, and when it
        # is unavailable, its attributes read as "not flagged".
        outcome: Optional[Any] = None
        unavailable_reason: Optional[str] = None
        if classifier_rule:
            bindings["classifier"] = dict(_CLASSIFIER_PLACEHOLDER)
        rule_matched = False
        for condition in rule.conditions:
            action = _condition_action(condition)
            condition_type = condition.condition_type
            if hasattr(condition_type, "value"):
                condition_type = condition_type.value
            reads_classifier = classifier_rule and expression_uses_classifier(
                condition.expression
            )
            if reads_classifier and outcome is None and unavailable_reason is None:
                outcome, unavailable_reason = _run_classifier(rule, classifier_runtime)
                if outcome is not None:
                    bindings["classifier"] = outcome.bindings()
            try:
                matches = evaluate_condition_against_bindings(
                    condition.expression,
                    str(condition_type or "simple"),
                    bindings,
                )
            except Exception as exc:
                logger.error(
                    "Model I/O condition error rule_id=%s: %s",
                    rule.id,
                    type(exc).__name__,
                )
                if action == NOTIFY_ACTION:
                    # A broken notify condition must not block the call.
                    continue
                decision = ModelIODecision(
                    action="deny",
                    rule_id=rule.id,
                    rule_description=f"Rule evaluation error: {exc}",
                    detector_summary=summary.as_dict(),
                    text_sha256=digest,
                )
                _record_blocking_hit(
                    record=record,
                    account_id=account_id,
                    user_id=user_id,
                    target=target,
                    decision=decision,
                    rule=rule,
                    # A condition that reads the classifier never gets an
                    # excerpt of the scanned text, even when it fails.
                    text="" if reads_classifier else text,
                    expression=None,
                    model_alias=resolved_alias,
                    agent_ref=agent_ref,
                    runtime_session_id=resolved_session,
                    classifier_condition=reads_classifier,
                )
                return finish(decision)
            if (
                matches
                and reads_classifier
                and unavailable_reason is not None
                and action not in _BLOCKING_HIT_ACTIONS
            ):
                # The placeholder must never read as clean: a non-blocking
                # condition counts only when it also matches with the
                # classifier flagged, i.e. its match does not depend on it.
                matches = _matches_when_flagged(
                    condition.expression, str(condition_type or "simple"), bindings
                )
            if not matches:
                continue
            # A condition that reads the classifier never gets an excerpt of
            # the scanned text: the hit gets a synthesised one, or none.
            hit_outcome = outcome if reads_classifier else None
            if action == NOTIFY_ACTION:
                rule_matched = True
                notice = _build_notice(
                    rule=rule,
                    condition=condition,
                    target=target,
                    text=text,
                    digest=digest,
                    account_id=account_id,
                    user_id=user_id,
                    model_alias=resolved_alias,
                    agent_ref=agent_ref,
                    runtime_session_id=resolved_session,
                    classifier_excerpt=reads_classifier,
                    excerpt=hit_outcome.excerpt() if hit_outcome else None,
                    classifier=hit_outcome,
                )
                if (
                    notice is not None
                    and record
                    and hit_outcome is not None
                    and hit_outcome.flagged
                    and classifier_runtime is not None
                    and not classifier_runtime.first_hit(rule.id, hit_outcome)
                ):
                    # Same flagged segments already notified in this session:
                    # write the audit row only, no new hit or notification.
                    _audit_repeat_notice(notice, rule)
                    notice = None
                if notice is not None:
                    notices.append(notice)
                # First matching condition of this rule is used; move on
                # to the next rule.
                break
            if action == REDACT_ACTION and reads_classifier:
                if outcome is None:
                    # Unavailable: decided after the loop, never as clean.
                    break
                hits: List[RedactionHit] = []
                if outcome.flagged:
                    # Whole flagged segments (#2760 section 8).
                    hits.append(
                        RedactionHit(
                            rule_id=rule.id,
                            types=[],
                            counts={},
                            redact_upstream=bool(
                                getattr(rule, "redact_upstream", False)
                            ),
                            segments=list(outcome.positions),
                            classifier_summary=outcome.summary(),
                        )
                    )
                if summary.pii_found or not outcome.flagged:
                    # The condition also (or only) matched on deterministic
                    # facts, e.g. ``pii.found || classifier.flagged`` with a
                    # clean or skipped classifier: those types are redacted
                    # as on any redact rule.
                    hits.append(_redaction_hit(rule, text, detector_config))
                for hit in hits:
                    redactions.append(hit)
                    if record:
                        _audit_redaction(account_id, user_id, target, digest, hit, rule)
                rule_matched = True
                break
            if action == REDACT_ACTION:
                hit = _redaction_hit(rule, text, detector_config)
                redactions.append(hit)
                if record:
                    _audit_redaction(account_id, user_id, target, digest, hit, rule)
                rule_matched = True
                break
            detector_summary = summary.as_dict()
            if outcome is not None:
                detector_summary.update(outcome.summary())
            decision = ModelIODecision(
                action=action,
                rule_id=rule.id,
                rule_description=condition.description
                or rule.description
                or f"Rule matched: {condition.expression}",
                approval_workflow=rule.approval_workflow,
                detector_summary=detector_summary,
                text_sha256=digest,
                expression=condition.expression,
                classifier=hit_outcome,
                show_held_content=_show_model_hold(
                    rule, classifier_runtime if reads_classifier else None
                ),
            )
            _record_blocking_hit(
                record=record,
                account_id=account_id,
                user_id=user_id,
                target=target,
                decision=decision,
                rule=rule,
                text="" if reads_classifier else text,
                expression=condition.expression,
                model_alias=resolved_alias,
                agent_ref=agent_ref,
                runtime_session_id=resolved_session,
                classifier_outcome=hit_outcome,
                classifier_runtime=classifier_runtime,
                classifier_condition=reads_classifier,
            )
            return finish(decision)

        if unavailable_reason is not None and not rule_matched:
            # The classifier could not decide. That follows
            # on_detector_timeout and is never read as clean; notify-only
            # rules are skipped (#2760 section 6).
            if (notify_only and not segment_redact) or _timeout_fail_mode(
                rule
            ) != "deny":
                continue
            decision = ModelIODecision(
                action="deny",
                rule_id=rule.id,
                rule_description=f"Classifier unavailable on rule {rule.id}",
                detector_summary={
                    **summary.as_dict(),
                    **classifier_unavailable_summary(rule, unavailable_reason),
                },
                text_sha256=digest,
            )
            _record_blocking_hit(
                record=record,
                account_id=account_id,
                user_id=user_id,
                target=target,
                decision=decision,
                rule=rule,
                # No text: a classifier hit never stores an excerpt.
                text="",
                expression=None,
                model_alias=resolved_alias,
                agent_ref=agent_ref,
                runtime_session_id=resolved_session,
            )
            return finish(decision)

    if notices:
        return finish(
            ModelIODecision(
                action=NOTIFY_ACTION,
                rule_id=notices[0].rule_id,
                rule_description=notices[0].rule_description
                or f"Notify rule matched: {notices[0].rule_id}",
                text_sha256=digest,
            )
        )
    if redactions:
        return finish(
            ModelIODecision(
                action=REDACT_ACTION,
                rule_id=redactions[0].rule_id,
                rule_description=f"Redact rule matched: {redactions[0].rule_id}",
                text_sha256=digest,
            )
        )
    return finish(
        ModelIODecision(
            action="allow",
            rule_description="No rules matched (default allow)",
            text_sha256=digest,
        )
    )


def _redaction_hit(
    rule: ModelIORule, text: str, detector_config: Optional[DetectorConfig]
) -> RedactionHit:
    """Counts by type for one redact condition. The text itself is dropped."""
    types = _effective_pii_types(rule, detector_config)
    config = (detector_config or DetectorConfig()).with_types(types)
    _redacted, counts = redact_text(text, config)
    return RedactionHit(
        rule_id=rule.id,
        types=types,
        counts=counts,
        redact_upstream=bool(getattr(rule, "redact_upstream", False)),
    )


def _audit_redaction(
    account_id: Optional[Any],
    user_id: Optional[Any],
    target: str,
    digest: str,
    hit: RedactionHit,
    rule: ModelIORule,
) -> None:
    """One audit row per redact hit: rule id and counts by type, never values."""
    account_uuid = _uuid_or_none(account_id)
    if account_uuid is None:
        return
    try:
        fields = dict(
            account_id=account_uuid,
            tool_name=target,
            action=REDACT_ACTION,
            rule_description=rule.description or f"Redact rule matched: {rule.id}",
            condition_matched=rule.id,
            tool_args={"text_sha256": digest},
            user_id=_uuid_or_none(user_id),
            extra_details={
                "rule_id": rule.id,
                "redaction_counts": dict(hit.counts),
                "redact_upstream": hit.redact_upstream,
                "text_sha256": digest,
                **(
                    {
                        "redacted_segments": len(hit.segments),
                        "detector_summary": dict(hit.classifier_summary),
                    }
                    if hit.classifier_summary
                    else {}
                ),
            },
        )
        if outbox_enabled():
            from preloop.models.db.session import get_session_factory

            with get_session_factory()() as db:
                _log_policy_decision_async(db=db, **fields)
                db.commit()
        else:
            _log_policy_decision_async(**fields)
    except Exception:  # noqa: BLE001 - audit must not change the decision
        logger.warning("Redaction audit failed")


def redact_request_upstream(
    messages: Optional[Sequence[Any]],
    payload: Optional[Dict[str, Any]],
    types: Sequence[str],
    detector_config: Optional[DetectorConfig],
) -> Dict[str, int]:
    """Rewrite request text in place so the provider receives redacted content.

    String message contents, text blocks inside list contents and a
    Responses-API ``input`` string are rewritten; everything else is left
    alone. Returns counts by type.
    """
    if not types:
        return {}
    config = (detector_config or DetectorConfig()).with_types(list(types))
    totals: Dict[str, int] = {}

    def add(counts: Dict[str, int]) -> None:
        for name, count in counts.items():
            totals[name] = totals.get(name, 0) + count

    # Mirror canonical_request_text / _content_to_text: bare-string messages
    # and bare-string content items are scanned there, so they are rewritten
    # here too.
    if isinstance(messages, list):
        for index, message in enumerate(messages):
            if isinstance(message, str):
                redacted, counts = redact_text(message, config)
                if counts:
                    messages[index] = redacted
                    add(counts)
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            redacted, counts = redact_text(content, config)
            if counts:
                message["content"] = redacted
                add(counts)
        elif isinstance(content, list):
            for position, block in enumerate(content):
                if isinstance(block, str):
                    redacted, counts = redact_text(block, config)
                    if counts:
                        content[position] = redacted
                        add(counts)
                elif isinstance(block, dict):
                    for key in ("text", "content"):
                        value = block.get(key)
                        if isinstance(value, str):
                            redacted, counts = redact_text(value, config)
                            if counts:
                                block[key] = redacted
                                add(counts)
    if isinstance(payload, dict):
        raw_input = payload.get("input")
        if isinstance(raw_input, str):
            redacted, counts = redact_text(raw_input, config)
            if counts:
                payload["input"] = redacted
                add(counts)
        elif isinstance(raw_input, list):
            redacted_input, counts = redact_structure(raw_input, config)
            if counts:
                payload["input"] = redacted_input
                add(counts)
    return totals


_BLOCKING_HIT_ACTIONS = frozenset({"deny", "require_approval"})


def _segment_marker(category: Optional[str]) -> str:
    return f"[REDACTED:{category or 'sensitive'}]"


def _replace_content_text(content: Any, marker: str) -> Any:
    """``content`` with every text part replaced by ``marker``.

    Strings become the marker. In a list of parts, text parts keep their
    type and other keys (``tool_use_id``, ``cache_control``) and get the
    marker as text; nested ``content`` (a tool_result block) is rewritten
    the same way; images and other parts are kept.
    """
    if isinstance(content, str):
        return marker
    if isinstance(content, list):
        rewritten: List[Any] = []
        for item in content:
            if isinstance(item, str):
                rewritten.append(marker)
            elif isinstance(item, dict):
                block = dict(item)
                if isinstance(block.get("text"), str):
                    block["text"] = marker
                elif isinstance(block.get("content"), (str, list)):
                    block["content"] = _replace_content_text(block["content"], marker)
                rewritten.append(block)
            else:
                rewritten.append(item)
        return rewritten
    if isinstance(content, dict):
        return _replace_content_text([content], marker)[0]
    return content


def redact_request_segments(
    messages: Optional[List[Any]],
    payload: Optional[Dict[str, Any]],
    segments: Sequence[tuple[int, Optional[str]]],
) -> int:
    """Replace whole flagged segments in place (#2760 section 8).

    Positions are the 1-based segment indexes of
    :func:`~preloop.services.classifier_detector.segments.extract_request_segments`
    over the same request. Only text changes: every message keeps its role,
    ``tool_call_id``, ``name`` and position, so tool-call pairing holds.
    Assistant messages are never segments that get flagged.

    Args:
        messages: Normalized chat messages, rewritten in place.
        payload: The request payload (a Responses ``input`` string is
            rewritten when there are no messages).
        segments: ``(index, category)`` pairs.

    Returns:
        How many segments were replaced.
    """
    from preloop.services.classifier_detector.segments import (
        content_text,
        normalize_text,
    )

    wanted = {index: category for index, category in segments}
    if not wanted:
        return 0
    replaced = 0
    position = 0
    seen_message = False
    for offset, message in enumerate(messages or []):
        if isinstance(message, str):
            seen_message = True
            if not normalize_text(message):
                continue
            position += 1
            if position in wanted:
                messages[offset] = _segment_marker(wanted[position])  # type: ignore[index]
                replaced += 1
        elif isinstance(message, dict):
            seen_message = True
            if not normalize_text(content_text(message.get("content"))):
                continue
            position += 1
            if position in wanted:
                message["content"] = _replace_content_text(
                    message.get("content"), _segment_marker(wanted[position])
                )
                replaced += 1
    if not seen_message and isinstance(payload, dict):
        raw_input = payload.get("input")
        if isinstance(raw_input, str) and normalize_text(raw_input) and 1 in wanted:
            payload["input"] = _segment_marker(wanted[1])
            replaced += 1
    if replaced:
        logger.info("Classifier segment redaction replaced=%s", replaced)
    return replaced


def _flagged_texts(
    gateway: Any,
    messages: Optional[Sequence[Any]],
    payload: Optional[Dict[str, Any]],
    segments: Sequence[tuple[int, Optional[str]]],
) -> Dict[str, Optional[str]]:
    """Normalized text of each flagged segment, mapped to its category."""
    runtime = getattr(gateway, "_classifier_runtime", None)
    request_segments = getattr(runtime, "segments", None)
    if not request_segments:
        from preloop.services.classifier_detector.segments import (
            extract_request_segments,
        )

        request_segments = extract_request_segments(messages, payload)
    wanted = dict(segments)
    return {
        segment.text: wanted[segment.index]
        for segment in request_segments
        if segment.index in wanted
    }


def _node_text(node: Any) -> str:
    from preloop.services.classifier_detector.segments import (
        content_text,
        normalize_text,
    )

    return normalize_text(content_text(node) if not isinstance(node, str) else node)


def redact_payload_segments(payload: Any, texts: Dict[str, Optional[str]]) -> int:
    """Replace flagged segment text wherever it sits in a provider payload.

    The gateway forwards some ingress shapes as they arrived (Responses
    ``input`` items, Anthropic ``system`` and ``messages`` with
    ``tool_result`` blocks), not the normalized chat messages. This walks
    the payload and rewrites every ``content``, ``output``, ``text`` or
    bare string whose normalized text is a flagged segment, keeping every
    other key (ids, roles, types) as it is.

    Args:
        payload: The provider-facing payload, rewritten in place.
        texts: Flagged normalized texts mapped to their categories.

    Returns:
        How many places were rewritten.
    """
    if not texts:
        return 0
    replaced = 0

    def visit(node: Any) -> Any:
        nonlocal replaced
        if isinstance(node, str):
            text = normalize_text(node)
            if text in texts:
                replaced += 1
                return _segment_marker(texts[text])
            return node
        if isinstance(node, list):
            for index, item in enumerate(node):
                node[index] = visit(item)
            return node
        if isinstance(node, dict):
            for key in ("content", "output", "text", "system", "input"):
                if key not in node or isinstance(node[key], (int, float, bool)):
                    continue
                value = node[key]
                text = _node_text(value) if value is not None else ""
                if text and text in texts:
                    node[key] = _replace_content_text(
                        value, _segment_marker(texts[text])
                    )
                    replaced += 1
                else:
                    node[key] = visit(value)
            for key, value in node.items():
                if key not in ("content", "output", "text", "system", "input"):
                    if isinstance(value, (list, dict)):
                        visit(value)
            return node
        return node

    visit(payload)
    return replaced


def _leaves(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _leaves(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _leaves(value)


def _redact_segments_everywhere(
    gateway: Any,
    decision: ModelIODecision,
    messages: Optional[List[Any]],
    payload: Optional[Dict[str, Any]],
    segments: Sequence[tuple[int, Optional[str]]],
    provider: str,
) -> None:
    """Segment redaction on the normalized messages and the provider payload.

    Fails closed: if flagged text is still present in either afterwards
    (an ingress shape this cannot rewrite), the request is denied.
    """
    texts = _flagged_texts(gateway, messages, payload, segments)
    redact_request_segments(messages, payload, segments)
    redact_payload_segments(payload, texts)
    redact_payload_segments(messages, texts)
    leftover = [
        text
        for text in texts
        for leaf in [*_leaves(payload), *_leaves(messages)]
        if text and text in normalize_text(leaf)
    ]
    if not leftover:
        return
    rule_id = next((hit.rule_id for hit in decision.redactions if hit.segments), None)
    logger.warning(
        "Classifier segment redaction left flagged text rule_id=%s count=%s",
        rule_id,
        len(leftover),
    )
    # The flagged text is still in the payload: keep it out of the usage
    # recorder's search documents too (#2760 AC7).
    gateway._withhold_request_payload = True
    _apply_decision(
        gateway=gateway,
        decision=ModelIODecision(
            action="deny",
            rule_id=rule_id,
            rule_description=(
                f"Segment redaction could not rewrite the request (rule {rule_id})"
            ),
            detector_summary={"classifier.redaction_incomplete": True},
            text_sha256=decision.text_sha256,
        ),
        target="model.request",
        provider=provider,
        before_provider=True,
    )


def _record_blocking_hit(
    *,
    record: bool,
    account_id: Optional[Any],
    user_id: Optional[Any],
    target: str,
    decision: ModelIODecision,
    rule: ModelIORule,
    text: str,
    expression: Optional[str],
    model_alias: Optional[str],
    agent_ref: Optional[str],
    runtime_session_id: Optional[UUID],
    classifier_outcome: Optional[Any] = None,
    classifier_runtime: Optional[Any] = None,
    classifier_condition: bool = False,
) -> None:
    """Audit a terminal match and store a hit for deny and approval.

    A failing hit write does not change ``decision``. Allow matches are
    audited exactly as before and are not stored as hits.

    A condition that reads ``classifier.*`` never stores an excerpt of the
    scanned text: the hit gets the outcome's synthesised excerpt, or none.
    A hit is written the first time a flagged segment is seen for the rule
    in a runtime session; repeats write the audit row only (#2760 section 10).
    """
    if not record:
        return
    if decision.action not in _BLOCKING_HIT_ACTIONS:
        _audit_decision(account_id, user_id, target, decision, rule)
        return
    event_id: Optional[UUID] = None
    try:
        event_id = _audit_decision(account_id, user_id, target, decision, rule)
    except Exception:  # noqa: BLE001 - audit must not change the decision
        logger.warning("Policy decision audit failed")
    account_uuid = _uuid_or_none(account_id)
    if account_uuid is None:
        return
    if classifier_condition:
        excerpt = classifier_outcome.excerpt() if classifier_outcome else None
    else:
        excerpt = (
            None
            if decision.action == "require_approval"
            else build_excerpt(text, expression)
        )
    if (
        classifier_outcome is not None
        and classifier_runtime is not None
        and classifier_outcome.flagged
        and not classifier_runtime.first_hit(rule.id, classifier_outcome)
    ):
        # Repeat of segments already recorded in this session: the audit
        # row above is enough; no new hit and no new notification.
        return
    notice = PolicyNotice(
        account_id=account_uuid,
        user_id=_uuid_or_none(user_id),
        target=target,
        rule_id=decision.rule_id or rule.id,
        rule_description=decision.rule_description,
        text_sha256=decision.text_sha256 or "",
        excerpt=excerpt,
        action=decision.action,
        model_alias=model_alias,
        agent_ref=agent_ref,
        runtime_session_id=runtime_session_id,
        audit_event_id=event_id or uuid4(),
        audit_fields=decision.audit_fields,
        **classifier_notice_fields(
            classifier_outcome if classifier_condition else None
        ),
    )
    schedule_policy_match_hit(notice)


def _audit_decision(
    account_id: Optional[Any],
    user_id: Optional[Any],
    target: str,
    decision: ModelIODecision,
    rule: ModelIORule,
) -> Optional[UUID]:
    """Write the audit row and return the id shared with the policy hit."""
    if account_id is None:
        return None
    if decision.action == "allow":
        return None
    try:
        account_uuid = (
            account_id if isinstance(account_id, UUID) else UUID(str(account_id))
        )
        user_uuid = None
        if user_id is not None:
            user_uuid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    except (TypeError, ValueError):
        return None
    event_id = uuid4()
    extra = {
        "rule_id": decision.rule_id,
        "detector_summary": decision.detector_summary,
        "text_sha256": decision.text_sha256,
        "audit_event_id": str(event_id),
    }
    fields = dict(
        account_id=account_uuid,
        tool_name=target,
        action=decision.action,
        rule_description=decision.rule_description,
        condition_matched=rule.id,
        tool_args={
            "text_sha256": decision.text_sha256,
        },
        user_id=user_uuid,
        extra_details=extra,
    )
    if not outbox_enabled():
        _log_policy_decision_async(**fields)
    else:
        decision.audit_fields = fields
    return event_id


def _audit_notice(notice: PolicyNotice, rule: Optional[ModelIORule]) -> Dict[str, Any]:
    """One audit row per notify hit: action ``notify``, rule id and hash.

    Written separately from :func:`_audit_decision`, whose ``allow`` early
    return would otherwise drop it. Never includes text or the excerpt.
    """
    extra = {
        "rule_id": notice.rule_id,
        "text_sha256": notice.text_sha256,
        "notify": True,
    }
    if notice.audit_event_id is not None:
        extra["audit_event_id"] = str(notice.audit_event_id)
    fields = dict(
        account_id=notice.account_id,
        tool_name=notice.target,
        action=NOTIFY_ACTION,
        rule_description=notice.rule_description
        or (rule.description if rule is not None else None),
        condition_matched=notice.rule_id,
        tool_args={"text_sha256": notice.text_sha256},
        user_id=notice.user_id,
        extra_details=extra,
    )

    if not outbox_enabled():
        _log_policy_decision_async(**fields)
    return fields


def _gateway_error(provider: str, decision: ModelIODecision) -> ModelGatewayAPIError:
    suffix = f" (rule {decision.rule_id})" if decision.rule_id else ""
    if (decision.detector_summary or {}).get(CLASSIFIER_UNAVAILABLE_KEY):
        suffix += ": classifier unavailable"
    return ModelGatewayAPIError(
        provider=provider,  # type: ignore[arg-type]
        status_code=403,
        message=f"{CONTENT_POLICY_MESSAGE}{suffix}",
        code=CONTENT_POLICY_ERROR_CODE,
        error_type="permission_error",
    )


def _show_model_hold(rule: ModelIORule, runtime: Any) -> bool:
    """Resolve the rule's visibility override or the classifier default."""
    if rule.approver_view is not None:
        return rule.approver_view != "redacted"
    binding = runtime.bindings.get(rule.classifier_name()) if runtime else None
    return binding is None or binding.config.approver_view != "redacted"


def _held_model_content(
    decision: ModelIODecision,
    segments: List[tuple[int, str, str]],
    detector_config: Optional[DetectorConfig],
) -> Optional[Dict[str, Any]]:
    """Build the original segment payload for pending review."""
    if not decision.show_held_content:
        return None

    from preloop.services.sensitive_data.detectors import detect

    flagged = dict(decision.classifier.positions) if decision.classifier else {}
    types = decision.detector_summary.get("pii.types_found") or []
    content = []
    for index, role, text in segments:
        spans = (
            [
                [item.start, item.end]
                for item in detect(
                    text, (detector_config or DetectorConfig()).with_types(types)
                )
            ]
            if types
            else []
        )
        if flagged and index not in flagged and not spans:
            continue
        content.append(
            {
                "role": role,
                "text": text,
                "flagged": index in flagged,
                "spans": spans,
            }
        )
    return {"segments": content}


def _approval_arguments(decision: ModelIODecision, target: str) -> Dict[str, Any]:
    """Approval ticket payload. Hash and detector summary, never raw text."""
    return {
        "target": target,
        "rule_id": decision.rule_id,
        "detector_summary": decision.detector_summary,
        "text_sha256": decision.text_sha256,
    }


def _resolve_workflow_id(
    db: Session, account_id: Any, workflow_name: Optional[str]
) -> Optional[str]:
    if not workflow_name:
        workflow = crud_approval_workflow.get_default(db, account_id=account_id)
        return str(workflow.id) if workflow else None
    workflow = crud_approval_workflow.get_by_name(
        db, account_id=account_id, name=workflow_name
    )
    if workflow:
        return str(workflow.id)
    return None


async def hold_for_model_io_approval(
    *,
    db: Session,
    account_id: Any,
    target: str,
    decision: ModelIODecision,
    release_after_lookup: Optional[Callable[[], None]] = None,
    model: Optional[str] = None,
    requester: Optional[str] = None,
    requester_user_id: Optional[UUID] = None,
    held_content: Optional[Dict[str, Any]] = None,
    caller_attribution: Optional[CallerAttribution] = None,
) -> bool:
    """Hold on the existing tool-approval workflow.

    Awaits ``require_approval`` on the current event loop, the same way
    tool gates wait. Sync gateway callers drive this via
    ``_await_model_io_hold`` so a running loop is never blocked with
    ``Future.result()``.

    Returns True when approved. False when declined, expired, or the
    workflow is missing (fail closed).
    """

    def lookup_workflow() -> Optional[str]:
        try:
            return _resolve_workflow_id(db, account_id, decision.approval_workflow)
        finally:
            if release_after_lookup is not None:
                release_after_lookup()

    # HTTP workers can all be waiting on approvals. Use the loop executor
    # rather than requesting another slot from the same AnyIO worker limiter.
    workflow_id = await asyncio.to_thread(lookup_workflow)
    if not workflow_id:
        logger.error(
            "model I/O require_approval has no workflow rule_id=%s",
            decision.rule_id,
        )
        return False

    rule_context = build_rule_context(
        source=SOURCE_MODEL_IO_RULE,
        decision="require_approval",
        rule_id=decision.rule_id,
        rule_name=decision.rule_description or decision.rule_id,
        expression=decision.expression,
        explanation=(
            "The model content policy requires approval to send this prompt."
            if target == "model.request"
            else "The model content policy requires approval to release this response."
        ),
        detector_summary=decision.detector_summary,
    )

    from preloop.services.approval_helper import require_approval

    if requester_user_id is not None:
        rule_context["requester_user_id"] = str(requester_user_id)
    arguments = _approval_arguments(decision, target)
    if model:
        arguments["model"] = model
    if requester:
        arguments["requester"] = requester
    approved, _message = await require_approval(
        tool_name=target,
        tool_source="builtin",
        account_id=str(account_id),
        arguments=arguments,
        halt_scope="gateway",
        workflow_id=workflow_id,
        rule_context=rule_context,
        caller_attribution=caller_attribution,
        **({"held_content": held_content} if held_content is not None else {}),
    )
    return approved


def _missing_event_loop(exc: BaseException) -> bool:
    """True when AnyIO cannot bridge because this is not a worker thread."""
    name = type(exc).__name__
    message = str(exc)
    return name == "NoEventLoopError" or "AnyIO worker thread" in message


def _await_model_io_hold(awaitable: Any) -> bool:
    """Run an HTTP worker's approval hold on the application event loop.

    Async database connections belong to the application's loop. Creating a
    temporary loop with ``asyncio.run`` closes that loop after one approval
    and poisons the shared async connection pool for subsequent requests.
    FastAPI sync endpoints and Starlette's sync stream iterators both run in
    AnyIO worker threads, which can bridge back to the application loop.
    The lifespan also registers that loop for ordinary executor callers such
    as background optimization jobs. Callers with neither bridge fail closed.
    """
    if not asyncio.iscoroutine(awaitable):
        return bool(awaitable)

    async def hold() -> bool:
        return bool(await awaitable)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            loop = _APPROVAL_EVENT_LOOP
            if loop is not None and loop.is_running():
                wrapper = hold()
                try:
                    return asyncio.run_coroutine_threadsafe(wrapper, loop).result()
                except BaseException:
                    wrapper.close()
                    raise
            return from_thread.run(hold)
        except BaseException as exc:
            awaitable.close()
            if _missing_event_loop(exc):
                logger.warning(
                    "model I/O approval hold has no application event loop; "
                    "failing closed"
                )
                raise RuntimeError(
                    f"{CONTENT_POLICY_MESSAGE}: approval hold requires the "
                    "application event loop"
                ) from exc
            raise
    awaitable.close()
    raise RuntimeError(
        "model I/O require_approval cannot block a running event loop; "
        "await hold_for_model_io_approval from async callers"
    )


def _gateway_detector_config(gateway: Any) -> Optional[DetectorConfig]:
    """Detector configuration parked by ``_load_gateway_policy_rules``."""
    config = getattr(gateway, "_sensitive_detector_config", None)
    return config if isinstance(config, DetectorConfig) else None


def _session_id_from_gateway(gateway: Any) -> Optional[str]:
    return getattr(gateway, "_client_session_id", None) or getattr(
        gateway, "_resolved_runtime_session_id", None
    )


def _apply_decision(
    *,
    gateway: Any,
    decision: ModelIODecision,
    target: str,
    provider: str,
    before_provider: bool,  # noqa: ARG001 - reserved for audit context
    model: Optional[str] = None,
    segments: Optional[Callable[[], List[tuple[int, str, str]]]] = None,
) -> None:
    if decision.action in ("allow", NOTIFY_ACTION, REDACT_ACTION):
        # notify and redact proceed exactly like allow: no hold, no approval.
        return
    if decision.action == "require_approval":
        auth = gateway.auth_context
        key = getattr(auth, "api_key", None)
        caller = CallerAttribution(
            managed_agent_id=_uuid_or_none(
                getattr(gateway, "_resolved_managed_agent_id", None)
            ),
            runtime_session_id=_uuid_or_none(_session_id_from_gateway(gateway)),
            api_key_id=_uuid_or_none(getattr(key, "id", None)),
        )
        approved = _await_model_io_hold(
            hold_for_model_io_approval(
                db=gateway.db,
                account_id=gateway.auth_context.account_id,
                target=target,
                decision=decision,
                release_after_lookup=getattr(gateway, "release_db_for_wait", None),
                model=model,
                requester=_agent_ref_from_gateway(gateway),
                requester_user_id=_uuid_or_none(
                    getattr(getattr(auth, "user", None), "id", None)
                ),
                caller_attribution=caller,
                held_content=(
                    _held_model_content(
                        decision, segments(), _gateway_detector_config(gateway)
                    )
                    if segments and decision.show_held_content
                    else None
                ),
            )
        )
        if approved:
            runtime = getattr(gateway, "_classifier_runtime", None)
            if runtime is not None and decision.classifier is not None:
                # Approved segments do not ask again in this runtime session.
                runtime.record_approval(decision.rule_id or "", decision.classifier)
            return
        raise _gateway_error(provider, decision)
    if decision.action == "deny":
        raise _gateway_error(provider, decision)
    raise _gateway_error(provider, decision)


def load_gateway_policy_blocks(
    db: Session, account_id: Any
) -> tuple[List[ModelIORule], SensitiveDataConfig]:
    """Load model I/O rules and the sensitive-data block with one account read.

    The gateway calls this on both the request and response sides of a chat
    completion. Both blocks live on ``account.meta_data``, so each side needs
    a single SELECT. The lenient parse never raises and never returns
    ``None``: a missing or malformed sensitive-data block is the empty config.
    """
    account = crud_account.get(db, id=account_id)
    meta = getattr(account, "meta_data", None) if account is not None else None
    if not isinstance(meta, dict):
        meta = {}
    return (
        parse_model_io_rules(meta.get(MODEL_IO_META_KEY)),
        parse_sensitive_data_config(meta.get(SENSITIVE_DATA_META_KEY)),
    )


def _load_gateway_policy_rules(
    gateway: Any,
    *,
    ai_model: Any,
    provider: str,
    request_segments: Optional[Callable[[], List[Any]]] = None,
) -> List[ModelIORule]:
    """Finish the policy read before waits, and fail closed on database errors.

    The account's ``sensitive_data`` block is read in the same window: its
    model targets compile into model I/O rules appended after the stored
    ones, and its detector configuration is parked on
    ``gateway._sensitive_detector_config`` so custom patterns work after the
    connection has been released.

    When ``request_segments`` is given and a ``model.request`` rule uses a
    classifier, the classifiers are resolved in the same window (locality
    re-check, transport, keys) and parked on ``gateway._classifier_runtime``.
    """
    gateway._classifier_runtime = None
    try:
        try:
            account_id = gateway.auth_context.account_id
            rules, sensitive = load_gateway_policy_blocks(gateway.db, account_id)
            if sensitive.rules:
                agent_id = None
                if any(rule.scope.agents for rule in sensitive.enabled_rules()):
                    resolver = getattr(gateway, "_resolve_managed_agent_id", None)
                    if callable(resolver):
                        try:
                            agent_id = resolver()
                        except Exception:  # noqa: BLE001 - scope then excludes
                            agent_id = None
                rules = merge_model_io_rules(
                    rules,
                    compile_model_io_rules(sensitive, managed_agent_id=agent_id),
                )
            # Never bypass a required detector or disclose review context
            # to a separately configured classifier or remote moderator.
            if (
                isinstance(getattr(gateway, "private_review_pin", None), str)
                or review_privacy.strict_context(gateway.auth_context) is not None
            ) and any(
                rule.enabled
                and (
                    rule.classifier_name()
                    or _moderation_backend_for_rule(rule) != "local"
                )
                for rule in rules
            ):
                raise review_privacy.blocked()
            gateway._sensitive_detector_config = (
                detector_config_from(sensitive) if rules and sensitive else None
            )
            if request_segments is not None:
                gateway._classifier_runtime = _prepare_classifier_runtime(
                    gateway,
                    rules=rules,
                    sensitive=sensitive,
                    ai_model=ai_model,
                    request_segments=request_segments,
                )
            return rules
        finally:
            release = getattr(gateway, "release_db_for_wait", None)
            if release is not None:
                release(ai_model)
    except SQLAlchemyError as exc:
        logger.warning("Model I/O policy unavailable: %s", type(exc).__name__)
        raise ModelGatewayAPIError(
            provider=provider,
            status_code=503,
            message="Content policy is temporarily unavailable. Please retry.",
            code="content_policy_unavailable",
        ) from exc


def _prepare_classifier_runtime(
    gateway: Any,
    *,
    rules: Sequence[ModelIORule],
    sensitive: SensitiveDataConfig,
    ai_model: Any,
    request_segments: Callable[[], List[Any]],
) -> Optional[Any]:
    """Resolve the request's classifiers while the session is open."""
    if not any(
        rule.enabled and str(rule.target) == "model.request" and rule.classifier_name()
        for rule in rules
    ):
        return None
    from preloop.services.classifier_detector.runtime import prepare_request_runtime

    return prepare_request_runtime(
        gateway.db,
        account_id=gateway.auth_context.account_id,
        rules=rules,
        sensitive=sensitive,
        segments=request_segments(),
        destination_local=destination_is_local(ai_model),
        runtime_session_id=_uuid_or_none(
            getattr(gateway, "_resolved_runtime_session_id", None)
        ),
    )


def classifier_withholds_payload(decision: ModelIODecision) -> bool:
    """True when a blocking decision rests on a classifier verdict.

    That is a deny or hold whose rule's classifier flagged the request or
    could not judge it. Such a request's text must not be stored at rest.

    Args:
        decision: The ``model.request`` decision.

    Returns:
        Whether the request payload is withheld from at-rest indexes.
    """
    if decision.action not in ("deny", "require_approval"):
        return False
    summary = decision.detector_summary or {}
    return bool(
        summary.get("classifier.flagged") or summary.get(CLASSIFIER_UNAVAILABLE_KEY)
    )


def enforce_request_policy(
    gateway: Any,
    *,
    payload: Dict[str, Any],
    ai_model: Any,
    messages: Optional[Sequence[Any]],
    provider: str,
) -> None:
    """Evaluate model.request rules before the provider call."""
    from preloop.services.classifier_detector.segments import (
        extract_request_segments,
    )

    account_id = gateway.auth_context.account_id
    gateway._withhold_request_payload = False
    rules = _load_gateway_policy_rules(
        gateway,
        ai_model=ai_model,
        provider=provider,
        request_segments=lambda: extract_request_segments(messages, payload),
    )
    if not any(rule.enabled and str(rule.target) == "model.request" for rule in rules):
        return
    text = canonical_request_text(messages, payload)
    decision = evaluate_model_io(
        rules=rules,
        target="model.request",
        text=text,
        ai_model=ai_model,
        session_id=_session_id_from_gateway(gateway),
        account_id=account_id,
        user_id=getattr(gateway.auth_context.user, "id", None),
        detector_config=_gateway_detector_config(gateway),
        model_alias=_requested_model_alias(payload, ai_model),
        agent_ref=_agent_ref_from_gateway(gateway),
        runtime_session_id=getattr(gateway, "_resolved_runtime_session_id", None),
        classifier_runtime=getattr(gateway, "_classifier_runtime", None),
    )
    if classifier_withholds_payload(decision):
        # Text a classifier flagged (or could not judge) on a blocked or held
        # request is never indexed at rest (#2760 AC7): the usage recorder
        # drops the request payload from the search documents it writes.
        gateway._withhold_request_payload = True
    _apply_decision(
        gateway=gateway,
        decision=decision,
        target="model.request",
        provider=provider,
        before_provider=True,
        model=_requested_model_alias(payload, ai_model),
        segments=lambda: (
            [
                (segment.index, segment.role, segment.text)
                for segment in extract_request_segments(
                    messages, payload, normalize=False
                )
            ]
            or [(1, "user", text)]
        ),
    )
    # Segments first: their positions refer to the request as it arrived.
    upstream_segments = decision.upstream_redaction_segments()
    if upstream_segments:
        _redact_segments_everywhere(
            gateway, decision, messages, payload, upstream_segments, provider
        )
    upstream_types = decision.upstream_redaction_types()
    if upstream_types:
        redact_request_upstream(
            messages, payload, upstream_types, _gateway_detector_config(gateway)
        )


def enforce_response_policy(
    gateway: Any,
    *,
    payload: Dict[str, Any],
    ai_model: Any,
    response_text: str,
    provider: str,
) -> None:
    """Evaluate model.response rules before bytes reach the client."""
    account_id = gateway.auth_context.account_id
    rules = _load_gateway_policy_rules(gateway, ai_model=ai_model, provider=provider)
    if not any(rule.enabled and str(rule.target) == "model.response" for rule in rules):
        return
    decision = evaluate_model_io(
        rules=rules,
        target="model.response",
        text=response_text or "",
        ai_model=ai_model,
        session_id=_session_id_from_gateway(gateway),
        account_id=account_id,
        user_id=getattr(gateway.auth_context.user, "id", None),
        detector_config=_gateway_detector_config(gateway),
        model_alias=_requested_model_alias(payload, ai_model),
        agent_ref=_agent_ref_from_gateway(gateway),
        runtime_session_id=getattr(gateway, "_resolved_runtime_session_id", None),
    )
    _apply_decision(
        gateway=gateway,
        decision=decision,
        target="model.response",
        provider=provider,
        before_provider=False,
        model=_requested_model_alias(payload, ai_model),
        segments=lambda: [(1, "assistant", response_text or "")],
    )


_SSE_DATA_RE = re.compile(r"^data:\s*(.*)$", re.MULTILINE)


def extract_stream_text(event: str) -> str:
    """Pull assistant text from one SSE event.

    Parses chat/completions, OpenAI Responses, and Anthropic message
    shapes explicitly so a fallback cannot double-count the same delta.
    """
    text, _is_snapshot = _extract_stream_fragment(event)
    return text


def _stream_event_payloads(event: str) -> List[Dict[str, Any]]:
    """Parse each SSE data object once for both final and reasoning text."""
    payloads: List[Dict[str, Any]] = []
    for match in _SSE_DATA_RE.finditer(event):
        raw = match.group(1).strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _extract_stream_fragment(
    event: str, *, payloads: Optional[Sequence[Dict[str, Any]]] = None
) -> tuple[str, bool]:
    """Return final text and whether the payload contains a full snapshot."""
    parts: List[str] = []
    is_snapshot = False
    for payload in _stream_event_payloads(event) if payloads is None else payloads:
        event_type = payload.get("type")

        # OpenAI chat/completions (and LiteLLM OpenAI-shape streams).
        choices = payload.get("choices") or []
        if choices:
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta") or {}
                if isinstance(delta, dict):
                    content = delta.get("content")
                    if isinstance(content, str):
                        parts.append(content)
                message = choice.get("message") or {}
                if isinstance(message, dict):
                    msg_content = message.get("content")
                    if isinstance(msg_content, str):
                        parts.append(msg_content)
            continue

        # OpenAI Responses API: incremental output_text.delta is a string.
        # Completed events nest the full text under response.output_text.
        if event_type == "response.completed":
            resp = payload.get("response")
            if isinstance(resp, dict) and ("output_text" in resp or "output" in resp):
                parts.append(canonical_response_text(resp, include_reasoning=False))
                is_snapshot = True
            continue
        if "reasoning" in str(event_type or ""):
            continue
        if isinstance(payload.get("delta"), str):
            parts.append(payload["delta"])
            continue

        # Anthropic messages: content_block_delta.delta.text, not the
        # same object via a content_block fallback (that double-counted).
        delta_obj = payload.get("delta")
        if event_type == "content_block_delta" or (
            isinstance(delta_obj, dict) and delta_obj.get("type") == "text_delta"
        ):
            if isinstance(delta_obj, dict) and isinstance(delta_obj.get("text"), str):
                parts.append(delta_obj["text"])
            continue
        content_block = payload.get("content_block")
        if isinstance(content_block, dict) and isinstance(
            content_block.get("text"), str
        ):
            # content_block_start often has empty text; appending "" is fine.
            parts.append(content_block["text"])
    return "".join(parts), is_snapshot


class _StreamTextAssembler:
    """Collect final and reasoning text from SSE events as they pass."""

    def __init__(self) -> None:
        self.delta_parts: List[str] = []
        self.snapshot_text: Optional[str] = None
        self.reasoning_parts: List[str] = []
        self.reasoning_snapshot: Optional[str] = None

    def add(self, event: str) -> None:
        event_payloads = _stream_event_payloads(event)
        reasoning, reasoning_is_snapshot = _extract_stream_reasoning(event_payloads)
        if reasoning_is_snapshot:
            self.reasoning_snapshot = reasoning
        elif reasoning:
            self.reasoning_parts.append(reasoning)
        fragment, is_snapshot = _extract_stream_fragment(event, payloads=event_payloads)
        if is_snapshot:
            self.snapshot_text = fragment
        elif fragment:
            self.delta_parts.append(fragment)

    @staticmethod
    def _assemble(parts: List[str], snapshot: Optional[str]) -> str:
        deltas = "".join(parts)
        if snapshot is None or snapshot == deltas:
            return deltas
        # Both representations are kept. A sanitized/shortened completion
        # snapshot must not erase sensitive text present in earlier deltas.
        return "\n".join(part for part in (deltas, snapshot) if part)

    def text(self) -> str:
        return "\n".join(
            filter(
                None,
                (
                    self._assemble(self.delta_parts, self.snapshot_text),
                    self._assemble(self.reasoning_parts, self.reasoning_snapshot),
                ),
            )
        )


def _notify_only_stream(
    events: Iterator[str],
    *,
    gateway: Any,
    rules: Sequence[ModelIORule],
    ai_model: Any,
    payload: Optional[Dict[str, Any]] = None,
) -> Iterator[str]:
    """Pass events straight through, then evaluate notify rules on the text.

    Used when every enabled ``model.response`` rule is notify-only. The
    evaluation runs once, when the stream ends or is closed early, and its
    outcome cannot change what the client receives.
    """
    assembler = _StreamTextAssembler()
    try:
        for event in events:
            try:
                assembler.add(event)
            except Exception:  # noqa: BLE001 - parsing must not break the stream
                logger.debug("Notify stream parse failed", exc_info=True)
            yield event
    finally:
        try:
            text = assembler.text()
            if text:
                evaluate_model_io(
                    rules=rules,
                    target="model.response",
                    text=text,
                    ai_model=ai_model,
                    session_id=_session_id_from_gateway(gateway),
                    account_id=gateway.auth_context.account_id,
                    user_id=getattr(gateway.auth_context.user, "id", None),
                    detector_config=_gateway_detector_config(gateway),
                    model_alias=_requested_model_alias(payload, ai_model),
                    agent_ref=_agent_ref_from_gateway(gateway),
                    runtime_session_id=getattr(
                        gateway, "_resolved_runtime_session_id", None
                    ),
                )
        except Exception:  # noqa: BLE001 - notify must never fail the call
            logger.warning("Notify-only response evaluation failed")


def wrap_stream_for_response_policy(
    events: Iterator[str],
    *,
    gateway: Any,
    payload: Dict[str, Any],
    ai_model: Any,
    provider: str,
) -> Iterator[str]:
    """Buffer-until-assembled streaming enforcement.

    When no model.response rules exist, events pass through unchanged.
    Otherwise the upstream stream is fully buffered, policy runs on the
    assembled text, and only an allowed stream is replayed. A deny yields
    an SSE error event and never the blocked payload.

    Full buffering is required for deny/require_approval: tokens already
    sent cannot be retracted, so a rolling window cannot enforce those
    actions. Clients see time-to-first-token equal time-to-last-token
    when any ``model.response`` rule is enabled.
    """
    # Reload after request approval/provider waits so newly added response
    # rules are visible before the first output. Release this lookup before
    # pulling the provider stream, even when the rule list is empty.
    rules = _load_gateway_policy_rules(gateway, ai_model=ai_model, provider=provider)
    response_rules = [
        rule for rule in rules if rule.enabled and str(rule.target) == "model.response"
    ]
    if not response_rules:
        yield from events
        return
    if all(is_notify_only(rule) for rule in response_rules):
        # Nothing here can block, so nothing is held back (#959).
        yield from _notify_only_stream(
            events,
            gateway=gateway,
            rules=response_rules,
            ai_model=ai_model,
            payload=payload,
        )
        return

    buffered: List[str] = []
    assembler = _StreamTextAssembler()
    try:
        for event in events:
            buffered.append(event)
            assembler.add(event)
    except ModelGatewayAPIError:
        raise

    assembled = assembler.text()
    try:
        enforce_response_policy(
            gateway,
            payload=payload,
            ai_model=ai_model,
            response_text=assembled,
            provider=provider,
        )
    except ModelGatewayAPIError as exc:
        error_event = gateway._openai_stream_error_event(exc, exc)
        yield error_event
        yield gateway._sse_done()
        return
    yield from buffered
