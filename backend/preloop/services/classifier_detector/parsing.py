"""Strict parsing of classifier replies (#2760 sections 6 and 9).

Anything that does not match the reply schema exactly is an error, and an
error is never read as ``clean``: the caller retries once and then reports
the classifier as unavailable.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Replies are short by construction; anything larger is not a verdict.
MAX_REPLY_CHARS = 64_000

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)
#: A leading reasoning block that a server left inline in ``content``
#: (thinking models behind a server that does not split it out).
_THINK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
_ITEM_KEYS = frozenset({"item", "verdict", "category", "confidence"})


class ClassifierReplyError(ValueError):
    """The reply is not a valid verdict set.

    Attributes:
        reason: Stable machine-readable reason (``not_json``,
            ``schema``, ``wrong_count``, ``unknown_category``, ...).
    """

    def __init__(self, reason: str, message: str) -> None:
        """Store the reason code alongside the message.

        Args:
            reason: Stable reason code.
            message: Human-readable detail; never contains scanned text.
        """
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class SegmentVerdict:
    """One item's verdict.

    Attributes:
        verdict: ``sensitive`` or ``clean``.
        category: Category of a sensitive verdict; ``None`` when clean.
        confidence: The model's reported confidence, 0 to 1.
    """

    verdict: str
    category: Optional[str]
    confidence: float

    @property
    def sensitive(self) -> bool:
        """True for a sensitive verdict."""
        return self.verdict == "sensitive"

    def flagged(self, threshold: float) -> bool:
        """True when sensitive at or above ``threshold``."""
        return self.sensitive and self.confidence >= threshold


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ClassifierReplyError("schema", "duplicate key in reply object")
    return dict(pairs)


def _reject_constant(name: str) -> Any:
    raise ClassifierReplyError("schema", f"non-finite number {name} in reply")


def _strip_think(raw: str) -> str:
    """Drop one leading ``<think>...</think>`` block, if any."""
    return _THINK_RE.sub("", raw, count=1)


def _strip_fence(raw: str) -> str:
    text = raw.strip()
    match = _FENCE_RE.match(text)
    return match.group(1).strip() if match else text


def parse_reply(
    raw: Optional[str],
    *,
    categories: Sequence[str],
    expected: int,
) -> List[SegmentVerdict]:
    """Parse and validate a reply that must judge ``expected`` items.

    A single surrounding Markdown code fence is tolerated for backends
    without schema-constrained decoding, and so is one leading
    ``<think>...</think>`` block from a thinking model whose server left its
    reasoning inline. A reply that is empty once that block is removed is
    ``empty``, not ``not_json``. Everything else must match the
    schema in :func:`preloop.services.classifier_detector.template.response_schema`:
    no extra keys, no duplicate keys, items numbered 1..expected exactly
    once, a known verdict, a category from ``categories`` on every sensitive
    verdict, a finite confidence in [0, 1].

    A clean verdict that names a category is accepted and the category
    dropped: it does not change the outcome.

    Args:
        raw: The reply content.
        categories: Allowed category names.
        expected: Number of items the call carried.

    Returns:
        Verdicts in item order.

    Raises:
        ClassifierReplyError: The reply is not a valid verdict set.
    """
    if raw is None or not raw.strip():
        raise ClassifierReplyError("empty", "empty reply")
    if len(raw) > MAX_REPLY_CHARS:
        raise ClassifierReplyError("too_long", "reply exceeds the size limit")
    raw = _strip_think(raw)
    if not raw.strip():
        raise ClassifierReplyError("empty", "reply holds only reasoning")
    try:
        payload = json.loads(
            _strip_fence(raw),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ClassifierReplyError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ClassifierReplyError("not_json", "reply is not JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {"verdicts"}:
        raise ClassifierReplyError(
            "schema", "reply must be an object with only 'verdicts'"
        )
    entries = payload["verdicts"]
    if not isinstance(entries, list):
        raise ClassifierReplyError("schema", "'verdicts' must be a list")
    if len(entries) != expected:
        raise ClassifierReplyError(
            "wrong_count", f"expected {expected} verdicts, got {len(entries)}"
        )
    allowed = set(categories)
    by_item: Dict[int, SegmentVerdict] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _ITEM_KEYS:
            raise ClassifierReplyError(
                "schema", f"each verdict needs exactly {sorted(_ITEM_KEYS)}"
            )
        item = entry["item"]
        if isinstance(item, bool) or not isinstance(item, int):
            raise ClassifierReplyError("schema", "'item' must be an integer")
        if not 1 <= item <= expected or item in by_item:
            raise ClassifierReplyError(
                "wrong_count", "item numbers must be 1..n, each once"
            )
        verdict = entry["verdict"]
        if verdict not in ("sensitive", "clean"):
            raise ClassifierReplyError("schema", "unknown verdict")
        confidence = entry["confidence"]
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ClassifierReplyError("schema", "'confidence' must be a number")
        confidence = float(confidence)
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ClassifierReplyError("schema", "'confidence' must be in [0, 1]")
        category = entry["category"]
        if category is not None and not isinstance(category, str):
            raise ClassifierReplyError("schema", "'category' must be a string")
        if verdict == "sensitive":
            if category is None:
                raise ClassifierReplyError(
                    "schema", "a sensitive verdict needs a category"
                )
            if category not in allowed:
                raise ClassifierReplyError(
                    "unknown_category", "category is not in the configured list"
                )
        else:
            if category is not None and category not in allowed:
                raise ClassifierReplyError(
                    "unknown_category", "category is not in the configured list"
                )
            category = None
        by_item[item] = SegmentVerdict(
            verdict=verdict, category=category, confidence=confidence
        )
    return [by_item[index] for index in range(1, expected + 1)]


def worst_verdict(verdicts: Sequence[SegmentVerdict]) -> SegmentVerdict:
    """The verdict that counts for text judged in several chunks.

    Sensitive beats clean; among sensitive verdicts the highest confidence
    wins; among clean ones the lowest confidence (least sure it is clean).

    Args:
        verdicts: Verdicts of the chunks of one text, at least one.

    Returns:
        The governing verdict.

    Raises:
        ValueError: ``verdicts`` is empty.
    """
    if not verdicts:
        raise ValueError("worst_verdict needs at least one verdict")
    sensitive = [item for item in verdicts if item.sensitive]
    if sensitive:
        return max(sensitive, key=lambda item: item.confidence)
    return min(verdicts, key=lambda item: item.confidence)
