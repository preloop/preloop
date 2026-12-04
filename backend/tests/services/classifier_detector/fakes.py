"""Shared fakes for classifier detector tests. No real model is ever called."""

from __future__ import annotations

import json
import re
import threading
from typing import Callable, Dict, List, Optional

from preloop.services.classifier_detector.client import (
    ClassifierCall,
    TransportReply,
)
from preloop.services.policy.classifier_schema import ClassifierDefinition

ITEM_RE = re.compile(r"<<<ITEM (\d+) ([0-9a-f]+)>>>\n(.*?)\n<<<END \1 \2>>>", re.DOTALL)


def classifier_definition(**overrides: object) -> ClassifierDefinition:
    """A valid synthetic classifier definition."""
    raw: Dict[str, object] = {
        "name": "program_secrets",
        "model": "local-classifier",
        "policy": "Flag internal program names, network layouts and unreleased designs.",
        "categories": [
            {"name": "program_name", "description": "An internal program"},
            {"name": "network_description", "description": "Internal networks"},
            {"name": "unreleased_design", "description": "A design not yet public"},
        ],
        "examples": [
            {
                "text": "the Tidewater rework slips to March",
                "verdict": "sensitive",
                "category": "program_name",
            },
            {"text": "gain falls off with distance", "verdict": "clean"},
        ],
    }
    raw.update(overrides)
    return ClassifierDefinition.model_validate(raw)


def items_in(call: ClassifierCall) -> List[str]:
    """The scanned items a call carries, parsed from the nonce markers."""
    return [match.group(3) for match in ITEM_RE.finditer(call.messages[1]["content"])]


def reply_for(verdicts: List[Dict[str, object]]) -> str:
    """Serialise a reply with item numbers filled in."""
    return json.dumps(
        {
            "verdicts": [
                {"item": index, **verdict}
                for index, verdict in enumerate(verdicts, start=1)
            ]
        }
    )


class ScriptedFake:
    """An OpenAI-compatible classifier fake driven by a judge function.

    ``judge(text)`` returns ``(verdict, category, confidence)`` for one item.
    ``replies`` overrides the reply text for the first calls (for invalid
    replies). Every call is recorded.
    """

    def __init__(
        self,
        judge: Optional[Callable[[str], tuple]] = None,
        *,
        replies: Optional[List[str]] = None,
        delay_s: float = 0.0,
        prompt_tokens: int = 100,
    ) -> None:
        """Configure the fake."""
        self.judge = judge or (lambda text: ("clean", None, 0.9))
        self.replies = list(replies or [])
        self.delay_s = delay_s
        self.prompt_tokens = prompt_tokens
        self.calls: List[ClassifierCall] = []
        self.lock = threading.Lock()
        self.release = threading.Event()
        self.release.set()

    def __call__(self, call: ClassifierCall) -> TransportReply:
        """Answer one call."""
        with self.lock:
            self.calls.append(call)
            scripted = self.replies.pop(0) if self.replies else None
        self.release.wait(timeout=10)
        if self.delay_s:
            threading.Event().wait(self.delay_s)
        if scripted is not None:
            return TransportReply(content=scripted, prompt_tokens=self.prompt_tokens)
        verdicts = []
        for text in items_in(call):
            verdict, category, confidence = self.judge(text)
            verdicts.append(
                {"verdict": verdict, "category": category, "confidence": confidence}
            )
        return TransportReply(
            content=reply_for(verdicts),
            prompt_tokens=self.prompt_tokens,
            completion_tokens=10 * len(verdicts),
        )


# --- Phase B helpers -------------------------------------------------------

SECRET_MARK = "SECRET"


def judge_secret(text: str) -> tuple:
    """Flag text containing ``SECRET`` as a program name, else clean."""
    if SECRET_MARK in text:
        return ("sensitive", "program_name", 0.93)
    return ("clean", None, 0.9)


class MemoryVerdictStore:
    """In-memory stand-in for the ``classifier_verdict`` table."""

    def __init__(self) -> None:
        """Start empty."""
        self.rows: Dict[tuple, object] = {}
        self.puts = 0

    def get_many(self, account_id, classifier_name, config_digest, keys):  # type: ignore[no-untyped-def]
        """Stored verdicts for ``keys``."""
        found = {}
        for key in keys:
            row = self.rows.get((str(account_id), classifier_name, config_digest, key))
            if row is not None:
                found[key] = row
        return found

    def put(  # type: ignore[no-untyped-def]
        self, account_id, classifier_name, config_digest, key, verdict, **_meta
    ) -> None:
        """Store one verdict."""
        self.puts += 1
        self.rows[(str(account_id), classifier_name, config_digest, key)] = verdict

    def put_many(  # type: ignore[no-untyped-def]
        self, account_id, classifier_name, config_digest, verdicts, **_meta
    ) -> None:
        """Store a batch (counted as one write)."""
        self.writes = getattr(self, "writes", 0) + 1
        for key, verdict in verdicts.items():
            self.put(account_id, classifier_name, config_digest, key, verdict)


class MemoryStateStore:
    """In-memory stand-in for ``classifier_segment_state``."""

    def __init__(self) -> None:
        """Start empty."""
        self.approved: set = set()
        self.hits: set = set()

    def approved_keys(self, account_id, session_id, rule_id, keys):  # type: ignore[no-untyped-def]
        """Approved keys of ``keys``."""
        return {k for k in keys if (str(session_id), rule_id, k) in self.approved}

    def mark_approved(self, account_id, session_id, rule_id, keys) -> None:  # type: ignore[no-untyped-def]
        """Record approvals."""
        for key in keys:
            self.approved.add((str(session_id), rule_id, key))

    def mark_hit(self, account_id, session_id, rule_id, keys):  # type: ignore[no-untyped-def]
        """Record hits; return first-time keys."""
        fresh = {k for k in keys if (str(session_id), rule_id, k) not in self.hits}
        for key in keys:
            self.hits.add((str(session_id), rule_id, key))
        return fresh
