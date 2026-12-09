"""Split a model request into segments and key them (#2760 section 3).

A segment is the system prompt, one message's text, or one tool result. Each
segment is judged alone and cached by a key that never reveals its text:

``segment_key = HMAC-SHA256(account key, config_hash || role || text)``

``config_hash`` covers everything the classifier is asked (the model's
upstream identifier, policy, categories, examples and the template version),
so changing any of it invalidates old verdicts. ``threshold`` is not part of
it: the cache stores the verdict and confidence, and the threshold is
applied at evaluation.

Assistant messages are never segments to classify: text the provider
generated already came from the provider (latency requirement 2 of #2762).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

from preloop.services.classifier_detector.template import TEMPLATE_VERSION
from preloop.services.policy.classifier_schema import ClassifierDefinition

ROLE_SYSTEM = "system"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
ROLE_TOOL = "tool"

#: Roles that are never sent to the classifier, whatever ``scan_roles`` says.
NEVER_SCANNED_ROLES = frozenset({ROLE_ASSISTANT})

_ROLE_ALIASES = {
    "developer": ROLE_SYSTEM,
    "system": ROLE_SYSTEM,
    "user": ROLE_USER,
    "human": ROLE_USER,
    "assistant": ROLE_ASSISTANT,
    "model": ROLE_ASSISTANT,
    "tool": ROLE_TOOL,
    "function": ROLE_TOOL,
}

#: Human labels used in the synthesised hit excerpt.
ROLE_LABELS = {
    ROLE_SYSTEM: "system prompt",
    ROLE_USER: "user message",
    ROLE_TOOL: "tool result",
    ROLE_ASSISTANT: "assistant message",
}

_TRAILING_SPACE = re.compile(r"[ \t]+\n")
_KEY_DOMAIN = b"preloop-classifier-segment-key-v1"


@dataclass(frozen=True)
class Segment:
    """One judged unit of a request.

    Attributes:
        role: ``system``, ``user``, ``tool`` or ``assistant``.
        index: 1-based position among the request's segments.
        total: Number of segments in the request.
        text: Normalized text. Never logged or stored.
    """

    role: str
    index: int
    total: int
    text: str

    @property
    def chars(self) -> int:
        """Length of the normalized text."""
        return len(self.text)


def normalize_text(text: str) -> str:
    """Normalize text so the same content always gets the same key.

    Unicode NFC, ``\\r\\n`` to ``\\n``, trailing spaces on each line removed,
    and the whole text stripped.

    Args:
        text: Raw segment text.

    Returns:
        The normalized text.
    """
    value = unicodedata.normalize("NFC", text).replace("\r\n", "\n")
    value = _TRAILING_SPACE.sub("\n", value)
    return value.strip()


def canonical_role(role: Any) -> str:
    """Map a provider role name onto one of the four segment roles.

    Args:
        role: Role as sent by the client.

    Returns:
        The segment role; unknown roles count as ``user`` (fail closed: they
        are scanned under the default ``scan_roles``).
    """
    if isinstance(role, str):
        return _ROLE_ALIASES.get(role.strip().lower(), ROLE_USER)
    return ROLE_USER


def content_text(content: Any) -> str:
    """Text of a message content: a string or a list of text parts.

    Args:
        content: Message ``content`` (string, list of parts, or None).

    Returns:
        The text parts joined with newlines.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                value = item.get("text")
                if not isinstance(value, str):
                    value = item.get("content")
                if isinstance(value, str):
                    parts.append(value)
                elif isinstance(value, list):
                    parts.append(content_text(value))
        return "\n".join(part for part in parts if part)
    if isinstance(content, dict):
        return content_text([content])
    return ""


def extract_request_segments(
    messages: Optional[Sequence[Any]],
    payload: Optional[Dict[str, Any]] = None,
    *,
    normalize: bool = True,
) -> List[Segment]:
    """Segments of a normalized chat request, in order.

    The gateway normalizes Chat Completions, Responses and Anthropic Messages
    input to chat messages before policy runs, so tool results arrive as
    ``role: tool`` messages and an Anthropic ``system`` as the first message.
    A Responses ``input`` string is used only when there are no messages.

    Args:
        messages: Normalized chat messages.
        payload: The request payload.
        normalize: Return the classifier input, or original text at the same positions.

    Returns:
        Every non-empty segment, assistant segments included (callers drop
        them before classification).
    """
    raw: List[tuple[str, str]] = []
    for message in messages or []:
        if isinstance(message, str):
            raw.append((ROLE_USER, message))
        elif isinstance(message, dict):
            raw.append(
                (
                    canonical_role(message.get("role")),
                    content_text(message.get("content")),
                )
            )
    if not raw and isinstance(payload, dict):
        raw_input = payload.get("input")
        if isinstance(raw_input, str):
            raw.append((ROLE_USER, raw_input))
    cleaned = []
    for role, text in raw:
        normalized = normalize_text(text)
        if normalized:
            cleaned.append((role, normalized if normalize else text))
    total = len(cleaned)
    return [
        Segment(role=role, index=index, total=total, text=text)
        for index, (role, text) in enumerate(cleaned, start=1)
    ]


def scanned_segments(
    segments: Iterable[Segment], scan_roles: Iterable[Any]
) -> List[Segment]:
    """Segments the classifier judges: in ``scan_roles``, never assistant.

    Args:
        segments: Request segments.
        scan_roles: The classifier's ``scan_roles`` (enum or string values).

    Returns:
        The segments to judge, in order.
    """
    roles = {str(getattr(role, "value", role)) for role in scan_roles}
    roles -= NEVER_SCANNED_ROLES
    return [segment for segment in segments if segment.role in roles]


def config_hash(config: ClassifierDefinition, model_identifier: str) -> str:
    """Hash of everything the classifier is asked.

    Covers the model's upstream identifier, policy, categories, examples,
    ``max_chunk_chars`` and the template version. Not ``threshold``, timeouts or roles: those change
    how a verdict is used, not the verdict.

    Args:
        config: The classifier definition.
        model_identifier: Upstream identifier of the resolved model.

    Returns:
        A 64-character hex digest.
    """
    payload = {
        "model": model_identifier,
        "policy": config.policy,
        "categories": [
            {"name": item.name, "description": item.description}
            for item in config.categories
        ],
        "examples": [
            {
                "text": item.text,
                "verdict": str(getattr(item.verdict, "value", item.verdict)),
                "category": item.category,
            }
            for item in config.examples
        ],
        "template": TEMPLATE_VERSION,
        # Chunking changes what one call sees, so it can change the verdict.
        "max_chunk_chars": config.max_chunk_chars,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def derive_account_key(account_secret: bytes) -> bytes:
    """The classifier key derived from an account's secret salt.

    Args:
        account_secret: The account's sensitive-data salt.

    Returns:
        A 32-byte key used only for segment keys.
    """
    return hmac.new(account_secret, _KEY_DOMAIN, hashlib.sha256).digest()


def segment_key(account_key: bytes, config_digest: str, role: str, text: str) -> str:
    """Keyed digest of one segment; reveals nothing about the text.

    Args:
        account_key: Key from :func:`derive_account_key`.
        config_digest: :func:`config_hash` of the classifier.
        role: Segment role.
        text: Normalized segment text.

    Returns:
        A 64-character hex digest.
    """
    message = b"\x00".join(
        [config_digest.encode("ascii"), role.encode("ascii"), text.encode("utf-8")]
    )
    return hmac.new(account_key, message, hashlib.sha256).hexdigest()
