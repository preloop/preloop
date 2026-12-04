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
