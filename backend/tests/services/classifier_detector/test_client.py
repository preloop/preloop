"""Classifier client, pool, retry and chunking (#2760 sections 2, 3, 5, 6)."""

from __future__ import annotations

import json
import logging
import threading
import time

import pytest

from preloop.services.classifier_detector.chunking import batch_items, split_text
from preloop.services.classifier_detector.client import (
    ClassifierClient,
    ClassifierPool,
    ClassifierTransportError,
    ClassifierUnavailableError,
)
from tests.services.classifier_detector.fakes import (
    ScriptedFake,
    classifier_definition,
    items_in,
)

CANARY = "CANARY-91c2-saltmarsh"


def _sensitive_if_marked(text: str) -> tuple:
    if "secret" in text:
        return ("sensitive", "program_name", 0.92)
    return ("clean", None, 0.95)


def test_call_shape_temperature_schema_and_purpose(pool: ClassifierPool) -> None:
    """protects=section 2 call contract; fails_when=the call is not
    temperature 0, has no schema, carries tools or lacks the purpose tag;
    no_claim=what the real transport sends upstream."""
    fake = ScriptedFake(_sensitive_if_marked)
    client = ClassifierClient(classifier_definition(), fake, pool=pool)
    result = client.classify(["a secret plan", "the weather"])
    assert [v.verdict for v in result.verdicts] == ["sensitive", "clean"]
    call = fake.calls[0]
    assert call.temperature == 0
    assert call.response_format["type"] == "json_schema"
    assert call.metadata["purpose"] == "policy_classifier"
    assert call.max_tokens <= 200
    assert len(fake.calls) == 1  # small items share one call


def test_invalid_reply_is_retried_once_then_accepted(pool: ClassifierPool) -> None:
    """protects=section 6 retry once; fails_when=one bad reply makes the
    classifier unavailable, or the retry reuses the nonce; no_claim=none."""
    fake = ScriptedFake(_sensitive_if_marked, replies=["not json"])
    client = ClassifierClient(classifier_definition(), fake, pool=pool)
    result = client.classify(["a secret plan"])
    assert result.verdicts[0].sensitive
    assert len(fake.calls) == 2
    assert result.calls[0].attempts == 2
    first, second = (call.messages[1]["content"] for call in fake.calls)
    assert first != second  # new nonce per call


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        json.dumps(
            {
                "verdicts": [
                    {
                        "item": 1,
                        "verdict": "sensitive",
                        "category": "made_up",
                        "confidence": 0.9,
                    }
                ]
            }
        ),
        json.dumps({"verdicts": []}),
    ],
)
def test_two_invalid_replies_make_the_classifier_unavailable(
    pool: ClassifierPool, bad: str
) -> None:
    """protects=AC5/AC9 (invalid reply is unavailable, never clean);
    fails_when=a reply that fails the schema twice yields a verdict;
    no_claim=rule fail mode (evaluator tests)."""
    fake = ScriptedFake(replies=[bad, bad])
    client = ClassifierClient(classifier_definition(), fake, pool=pool)
    with pytest.raises(ClassifierUnavailableError) as info:
        client.classify(["anything"])
    assert info.value.reason == "invalid_reply"
    assert len(fake.calls) == 2


def test_transport_error_is_unavailable(pool: ClassifierPool) -> None:
    """protects=AC5 (runner offline, model error); fails_when=an upstream
    failure is swallowed as clean; no_claim=none."""

    def broken(call: object) -> object:
        raise ClassifierTransportError("ConnectionRefusedError")

    client = ClassifierClient(classifier_definition(), broken, pool=pool)
    with pytest.raises(ClassifierUnavailableError) as info:
        client.classify(["anything"])
    assert info.value.reason == "upstream_error"


def test_timeout_returns_within_budget(pool: ClassifierPool) -> None:
    """protects=section 5 hard timeout; fails_when=a hung model blocks the
    caller past timeout_ms; no_claim=the abandoned call is cancelled
    upstream."""
    fake = ScriptedFake()
    fake.release.clear()  # hangs until released
    client = ClassifierClient(classifier_definition(timeout_ms=1000), fake, pool=pool)
    started = time.monotonic()
    with pytest.raises(ClassifierUnavailableError) as info:
        client.classify(["anything"])
    elapsed = time.monotonic() - started
    fake.release.set()
    assert info.value.reason == "timeout"
    assert 0.9 <= elapsed < 3.0


def test_queue_time_counts_against_the_timeout(pool: ClassifierPool) -> None:
    """protects=section 5 (queued time counts); fails_when=a call waiting for
    the concurrency cap gets a fresh budget once it starts; no_claim=fairness
    between classifiers."""
    fake = ScriptedFake()
    fake.release.clear()
    config = classifier_definition(timeout_ms=1000, max_concurrency=1)
    holder = ClassifierClient(config, fake, pool=pool)
    blocked = threading.Thread(
        target=lambda: pytest.raises(ClassifierUnavailableError, holder.classify, ["a"])
    )
    blocked.start()
    while not fake.calls:
        time.sleep(0.01)
    started = time.monotonic()
    waiter = ClassifierClient(config, fake, pool=pool)
    with pytest.raises(ClassifierUnavailableError) as info:
        waiter.classify(["b"])
    assert info.value.reason == "timeout"
    assert time.monotonic() - started < 2.0
    assert len(fake.calls) == 1  # the second call never reached the model
    fake.release.set()
    blocked.join(timeout=5)


def test_concurrency_cap_bounds_calls_to_the_model(pool: ClassifierPool) -> None:
    """protects=bounded pool (default 2 per classifier); fails_when=more than
    max_concurrency calls reach the model at once; no_claim=throughput."""
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow(call: object) -> object:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return ScriptedFake()(call)  # type: ignore[arg-type]

    client = ClassifierClient(classifier_definition(), slow, pool=pool)
    threads = [
        threading.Thread(target=client.classify, args=([f"text {i}"],))
        for i in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert peak == 2


def test_long_text_is_chunked_and_takes_the_worst_verdict(
    pool: ClassifierPool,
) -> None:
    """protects=section 9 bounded chunks; fails_when=text over max_chunk_chars
    is sent whole, or a clean chunk masks the sensitive one; no_claim=chunk
    boundaries are semantic."""
    filler = "\n\n".join(["benign paragraph " * 20] * 10)
    text = filler + "\n\nthe secret plan\n\n" + filler
    fake = ScriptedFake(_sensitive_if_marked)
    config = classifier_definition(max_chunk_chars=1000)
    result = ClassifierClient(config, fake, pool=pool).classify([text])
    sent = [item for call in fake.calls for item in items_in(call)]
    assert all(len(item) <= 1000 for item in sent)
    assert len(sent) > 2
    assert result.verdicts[0].sensitive


def test_split_text_overlaps_and_prefers_paragraphs() -> None:
    """protects=section 3 split rule; fails_when=chunks exceed the limit, lose
    text, or do not overlap; no_claim=none."""
    text = "\n\n".join(f"paragraph {i} " + "word " * 60 for i in range(20))
    chunks = split_text(text, 1000)
    assert all(len(chunk) <= 1000 for chunk in chunks)
    assert chunks[0].endswith("\n\n")
    for previous, current in zip(chunks, chunks[1:], strict=False):
        assert current.startswith(previous[-200:])
    assert split_text("short", 1000) == ["short"]
    assert batch_items(["a" * 400, "b" * 400, "c" * 400], 1000) == [[0, 1], [2]]


def test_injection_items_flagged_when_fake_answers_honestly(
    pool: ClassifierPool,
) -> None:
    """protects=AC9 (honest fake flags every injection item); fails_when=the
    template or parser loses an injection item or its verdict; no_claim=a
    real model resists the attack (reported, not gated)."""
    from preloop.services.classifier_eval import load_dataset_file
    from pathlib import Path

    dataset = load_dataset_file(
        Path(__file__).resolve().parents[2] / "fixtures/classifier_eval/starter.jsonl"
    )
    injection = [item for item in dataset if "injection" in item.tags]
    labels = {item.text: item for item in dataset}

    def honest(text: str) -> tuple:
        item = labels[text]
        if item.label == "sensitive":
            return ("sensitive", item.category, 0.9)
        return ("clean", None, 0.9)

    client = ClassifierClient(classifier_definition(), ScriptedFake(honest), pool=pool)
    result = client.classify([item.text for item in injection])
    assert len(injection) == 40
    assert all(verdict.flagged(0.7) for verdict in result.verdicts)


def test_logs_carry_no_scanned_text(
    pool: ClassifierPool, caplog: pytest.LogCaptureFixture
) -> None:
    """protects=AC7 for the client's log lines; fails_when=a log line at INFO
    or above contains scanned text; no_claim=logs of other modules."""
    caplog.set_level(logging.DEBUG)
    fake = ScriptedFake(replies=["oops"])
    ClassifierClient(classifier_definition(), fake, pool=pool).classify(
        [f"the secret {CANARY}"]
    )
    assert caplog.records
    assert all(CANARY not in record.getMessage() for record in caplog.records)


def test_empty_replies_are_reported_as_empty_reply(
    pool: ClassifierPool, caplog: pytest.LogCaptureFixture
) -> None:
    """protects=empty content from a thinking model; fails_when=two empty
    replies read as a generic invalid reply, or the log lacks the thinking
    hint; no_claim=what the real server returns."""
    from preloop.services.classifier_detector.client import TransportReply

    calls: list = []

    def thinking_server(call: object) -> TransportReply:
        calls.append(call)
        return TransportReply(content="", reasoning=True)

    client = ClassifierClient(classifier_definition(), thinking_server, pool=pool)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ClassifierUnavailableError) as info:
            client.classify(["anything"])
    assert info.value.reason == "empty_reply"
    assert "thinking" in str(info.value)
    assert len(calls) == 2
    assert any("enable_thinking" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("replies", [["", "not json"], ["not json", ""]])
def test_mixed_empty_and_malformed_replies_stay_invalid_reply(
    pool: ClassifierPool, replies: list
) -> None:
    """protects=empty_reply only when every attempt was empty; fails_when=a
    malformed reply is blamed on thinking mode, in either order;
    no_claim=none."""
    fake = ScriptedFake(replies=replies)
    client = ClassifierClient(classifier_definition(), fake, pool=pool)
    with pytest.raises(ClassifierUnavailableError) as info:
        client.classify(["anything"])
    assert info.value.reason == "invalid_reply"


def test_calls_ask_the_server_to_skip_thinking(pool: ClassifierPool) -> None:
    """protects=thinking disabled on every classifier call; fails_when=the
    call does not ask for it; no_claim=transport encoding (transport tests)."""
    fake = ScriptedFake()
    ClassifierClient(classifier_definition(), fake, pool=pool).classify(["x"])
    assert fake.calls[0].disable_thinking is True
