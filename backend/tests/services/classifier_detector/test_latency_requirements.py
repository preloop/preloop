"""Phase B latency requirements from #2762: a stable, prefix-cacheable prompt,
no assistant text, and tool results classified on arrival."""

from __future__ import annotations

import concurrent.futures
import json
import threading
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

from preloop.services.classifier_detector.cache import VerdictCache
from preloop.services.classifier_detector.client import (
    ClassifierCall,
    ClassifierClient,
    ClassifierPool,
)
from preloop.services.classifier_detector.runtime import (
    preclassify_tool_result,
    tool_result_text,
)
from preloop.services.classifier_detector.template import build_prompt
from preloop.services.classifier_detector.transport import _runner_transport
from preloop.services.model_content_policy import evaluate_model_io
from preloop.services.policy.schema import SensitiveDataConfig
from tests.services.classifier_detector.fakes import (
    MemoryVerdictStore,
    ScriptedFake,
    classifier_definition,
    items_in,
    judge_secret,
)
from tests.services.classifier_detector.phase_b import (
    ACCOUNT_ID,
    binding,
    rule,
    runtime,
)

TOOL_TEXT = "line one of the file\nline two mentions SECRET plans"


def _tool_result() -> Any:
    return SimpleNamespace(
        is_error=False,
        content=[
            SimpleNamespace(type="text", text="line one of the file"),
            SimpleNamespace(type="text", text="line two mentions SECRET plans  "),
        ],
    )


def _request_with_tool_result() -> List[Dict[str, Any]]:
    return [
        {"role": "user", "content": "read the file"},
        {"role": "assistant", "content": "calling the tool"},
        {
            "role": "tool",
            "content": [
                {"type": "text", "text": "line one of the file"},
                {"type": "text", "text": "line two mentions SECRET plans"},
            ],
        },
    ]


def _preclassify(fake: ScriptedFake, cache: VerdictCache, store: Any, pool: Any) -> int:
    def fake_bindings(db: Any, account_id: Any, sensitive: Any, names: Any) -> Any:
        return {"program_secrets": binding(fake)}

    with patch(
        "preloop.services.classifier_detector.runtime.resolve_bindings",
        side_effect=fake_bindings,
    ):
        return preclassify_tool_result(
            None,  # type: ignore[arg-type]
            account_id=ACCOUNT_ID,
            rules=[rule()],
            sensitive=SensitiveDataConfig(),
            result=_tool_result(),
            store=store,
            cache=cache,
            pool=pool,
        )


def test_tool_result_text_matches_the_request_segment() -> None:
    """protects=key equality between the MCP result and the tool message the
    agent forwards; fails_when=pre-classification can never be a cache hit;
    no_claim=clients that rewrite tool output before forwarding it."""
    assert tool_result_text(_tool_result()) == TOOL_TEXT


def test_tool_result_classified_on_arrival_needs_no_call_on_the_request(
    pool: ClassifierPool,
) -> None:
    """protects=#2762 latency item 3 acceptance (a tool result classified on
    arrival produces no classifier call on the following model request);
    fails_when=the request classifies the tool result again; no_claim=the
    user message, which is new and classified on the request."""
    fake = ScriptedFake(judge_secret)
    cache = VerdictCache()
    store = MemoryVerdictStore()
    assert _preclassify(fake, cache, store, pool) == 1
    for _ in range(500):
        if store.puts:
            break
        threading.Event().wait(0.01)
    assert [items_in(call) for call in fake.calls] == [[TOOL_TEXT]]
    rt = runtime(
        _request_with_tool_result(), binding(fake), store=store, cache=cache, pool=pool
    )
    decision = evaluate_model_io(
        rules=[rule()],
        target="model.request",
        text="x",
        classifier_runtime=rt,
        record=False,
    )
    assert decision.action == "deny"
    sent = [item for call in fake.calls[1:] for item in items_in(call)]
    assert sent == ["read the file"]
    assert decision.detector_summary["classifier.cache_hit"] is True


def test_request_waits_on_an_inflight_preclassification(pool: ClassifierPool) -> None:
    """protects=#2762 latency item 3 in-flight dedupe (the request path waits on
    the arrival classification instead of starting another); fails_when=a
    second call is made for the same tool result; no_claim=none."""
    fake = ScriptedFake(judge_secret)
    fake.release.clear()
    cache = VerdictCache()
    assert _preclassify(fake, cache, MemoryVerdictStore(), pool) == 1
    rt = runtime(
        [{"role": "tool", "content": TOOL_TEXT}], binding(fake), cache=cache, pool=pool
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            evaluate_model_io,
            rules=[rule()],
            target="model.request",
            text="x",
            classifier_runtime=rt,
            record=False,
        )
        threading.Event().wait(0.2)
        fake.release.set()
        decision = future.result(timeout=10)
    assert decision.action == "deny"
    assert len(fake.calls) == 1


def test_assistant_segments_never_reach_the_classifier(pool: ClassifierPool) -> None:
    """protects=#2762 latency item 2 acceptance; fails_when=assistant text is
    sent, even when scan_roles lists assistant; no_claim=none."""
    fake = ScriptedFake(judge_secret)
    rt = runtime(
        [
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": "assistant SECRET reply"},
        ],
        binding(fake, scan_roles=["user", "assistant", "tool", "system"]),
        pool=pool,
    )
    decision = evaluate_model_io(
        rules=[rule()],
        target="model.request",
        text="x",
        classifier_runtime=rt,
        record=False,
    )
    assert decision.action == "allow"
    assert [item for call in fake.calls for item in items_in(call)] == ["question"]


def test_system_message_is_independent_of_the_batch() -> None:
    """protects=#2762 latency item 1 (stable policy prefix); fails_when=the
    system message changes with item count or content; no_claim=none."""
    config = classifier_definition()
    one = build_prompt(config, ["a"]).messages[0]
    three = build_prompt(config, ["b", "c", "d"]).messages[0]
    assert one == three


def test_classifier_request_body_has_a_byte_identical_prefix(
    pool: ClassifierPool,
) -> None:
    """protects=#2762 latency item 1 acceptance (byte-identical prefix across
    calls, cache_prompt on); fails_when=anything before the scanned text
    varies between calls; no_claim=the backend's own cache behaviour."""
    bodies: List[Dict[str, Any]] = []

    def fake_completion(model: Any, body: Dict[str, Any], **_: Any) -> Any:
        bodies.append(body)
        count = len(items_in(ClassifierCall("m", body["messages"], {}, 1, 1.0, {})))
        verdicts = [
            {"item": n, "verdict": "clean", "category": None, "confidence": 0.9}
            for n in range(1, count + 1)
        ]
        message = SimpleNamespace(content=json.dumps({"verdicts": verdicts}))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    model = SimpleNamespace(
        id="m-1",
        account_id=ACCOUNT_ID,
        runner_id="runner-1",
        api_endpoint=None,
        model_identifier="qwen-local",
        model_parameters={},
    )
    with patch(
        "preloop.services.runner_model_proxy.runner_completion",
        side_effect=fake_completion,
    ):
        transport = _runner_transport(model)
        client = ClassifierClient(classifier_definition(), transport, pool=pool)
        client.classify(["first text"])
        client.classify(["second", "and third, longer text"])
    assert all(body["cache_prompt"] is True for body in bodies)
    encoded = [json.dumps(body) for body in bodies]
    system = json.dumps(bodies[0]["messages"][0])
    prefix_end = encoded[0].index(system) + len(system)
    assert encoded[0][:prefix_end] == encoded[1][:prefix_end]


def test_mcp_hook_is_inert_with_the_flag_off_and_never_raises(
    monkeypatch: Any,
) -> None:
    """protects=the tool call path (pre-classification never fails or slows a
    tool call when off, and swallows errors when on); fails_when=the hook
    runs with the flag off or propagates an error; no_claim=none."""
    import asyncio

    from preloop.services import dynamic_fastmcp

    calls: List[Any] = []

    def boom(*args: Any) -> int:
        calls.append(args)
        raise RuntimeError("database down")

    monkeypatch.setattr(dynamic_fastmcp, "_preclassify_tool_result_sync", boom)
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "")
    asyncio.run(dynamic_fastmcp._preclassify_tool_result("acct", _tool_result()))
    assert calls == []
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    asyncio.run(dynamic_fastmcp._preclassify_tool_result("acct", _tool_result()))
    assert len(calls) == 1
