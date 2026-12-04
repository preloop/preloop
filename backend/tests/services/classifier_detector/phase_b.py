"""Builders shared by the Phase B tests. Fake classifier only."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from preloop.services.classifier_detector.cache import ClassifierBinding, VerdictCache
from preloop.services.classifier_detector.client import ClassifierPool
from preloop.services.classifier_detector.runtime import ClassifierRuntime
from preloop.services.classifier_detector.segments import (
    config_hash,
    extract_request_segments,
)
from preloop.services.policy.schema import ModelIORule
from tests.services.classifier_detector.fakes import (
    MemoryStateStore,
    MemoryVerdictStore,
    ScriptedFake,
    classifier_definition,
    judge_secret,
)

ACCOUNT_ID = uuid.UUID("00000000-0000-4000-8000-00000000c1a5")
ACCOUNT_KEY = b"k" * 32


def binding(
    fake: Optional[ScriptedFake] = None,
    *,
    unavailable: Optional[str] = None,
    model_identifier: str = "local/qwen-test",
    **config: Any,
) -> ClassifierBinding:
    """A resolved classifier bound to a scripted fake."""
    definition = classifier_definition(**config)
    return ClassifierBinding(
        account_id=ACCOUNT_ID,
        config=definition,
        config_digest=config_hash(definition, model_identifier),
        account_key=ACCOUNT_KEY,
        transport=fake if fake is not None else ScriptedFake(judge_secret),
        unavailable=unavailable,
        model_alias=definition.model,
    )


def runtime(
    messages: List[Dict[str, Any]],
    bound: ClassifierBinding,
    *,
    store: Optional[MemoryVerdictStore] = None,
    state: Optional[MemoryStateStore] = None,
    cache: Optional[VerdictCache] = None,
    pool: Optional[ClassifierPool] = None,
    session: Optional[uuid.UUID] = None,
    destination_local: bool = False,
) -> ClassifierRuntime:
    """A request runtime over ``messages`` with in-memory stores."""
    return ClassifierRuntime(
        account_id=ACCOUNT_ID,
        segments=extract_request_segments(messages),
        bindings={bound.name: bound},
        destination_local=destination_local,
        runtime_session_id=session,
        store=store if store is not None else MemoryVerdictStore(),
        state=state if state is not None else MemoryStateStore(),
        cache=cache if cache is not None else VerdictCache(),
        pool=pool,
    )


def rule(action: str = "deny", **overrides: Any) -> ModelIORule:
    """A model.request rule bound to ``program_secrets``."""
    raw: Dict[str, Any] = {
        "id": "classify-secrets",
        "target": "model.request",
        "detectors": {"classifier": {"name": "program_secrets"}},
        "conditions": [{"expression": "classifier.flagged == true", "action": action}],
    }
    if action == "require_approval":
        raw["approval_workflow"] = "security-review"
    raw.update(overrides)
    return ModelIORule.model_validate(raw)
