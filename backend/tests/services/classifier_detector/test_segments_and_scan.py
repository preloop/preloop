"""Phase B: segmentation, keys and delta-only scanning (#2760 section 3)."""

from __future__ import annotations

import threading
from typing import Any, Dict, List

import pytest

from preloop.services.classifier_detector.cache import (
    VerdictCache,
    scan_segments,
)
from preloop.services.classifier_detector.client import (
    ClassifierPool,
    ClassifierUnavailableError,
)
from preloop.services.classifier_detector.segments import (
    Segment,
    config_hash,
    extract_request_segments,
    normalize_text,
    scanned_segments,
    segment_key,
)
from tests.services.classifier_detector.fakes import (
    MemoryVerdictStore,
    ScriptedFake,
    classifier_definition,
    items_in,
    judge_secret,
)
from tests.services.classifier_detector.phase_b import binding

ROLES = ["user", "tool", "system"]


def test_segments_one_per_message_with_roles() -> None:
    """protects=section 3 segmentation (system, each message, each tool result);
    fails_when=messages are merged or roles are lost; no_claim=provider formats
    other than the gateway's normalized chat form."""
    segments = extract_request_segments(
        [
            {"role": "system", "content": "be helpful"},
            {"role": "user", "content": [{"type": "text", "text": "hi"}]},
            {"role": "assistant", "content": "hello"},
            {"role": "tool", "content": "file body"},
            {"role": "developer", "content": "dev note"},
            {"role": "user", "content": "   "},
        ]
    )
    assert [(s.role, s.index, s.total) for s in segments] == [
        ("system", 1, 5),
        ("user", 2, 5),
        ("assistant", 3, 5),
        ("tool", 4, 5),
        ("system", 5, 5),
    ]


def test_assistant_segments_are_never_scanned() -> None:
    """protects=latency item 2 (never classify assistant messages, even when
    scan_roles lists assistant); fails_when=assistant text reaches the
    classifier; no_claim=none."""
    segments = extract_request_segments(
        [{"role": "assistant", "content": "a"}, {"role": "user", "content": "u"}]
    )
    kept = scanned_segments(segments, ["user", "assistant", "tool", "system"])
    assert [s.role for s in kept] == ["user"]


def test_normalization_gives_equal_keys_for_equal_content() -> None:
    """protects=stable keys across resends; fails_when=CRLF or trailing spaces
    change the key; no_claim=semantic equivalence."""
    assert normalize_text("a  \r\nb \n") == normalize_text("a\nb")
    digest = config_hash(classifier_definition(), "m")
    key = segment_key(b"k" * 32, digest, "user", normalize_text("a\nb"))
    assert key == segment_key(b"k" * 32, digest, "user", normalize_text("a \r\nb"))
    assert key != segment_key(b"k" * 32, digest, "tool", normalize_text("a\nb"))
    assert key != segment_key(b"j" * 32, digest, "user", normalize_text("a\nb"))
    assert "a\nb" not in key


@pytest.mark.parametrize(
    "change,rescans",
    [
        ({"policy": "Flag something else entirely, please."}, True),
        ({"examples": []}, True),
        (
            {"categories": [{"name": "program_name", "description": "Changed"}]},
            True,
        ),
        ({"max_chunk_chars": 4000}, True),
        ({"threshold": 0.2}, False),
        ({"timeout_ms": 20000}, False),
        ({"scan_roles": ["user"]}, False),
    ],
)
def test_config_hash_covers_what_the_classifier_is_asked(
    change: Dict[str, Any], rescans: bool
) -> None:
    """protects=AC3 invalidation (policy, examples, categories rescan;
    threshold does not); fails_when=a prompt change reuses old verdicts or a
    threshold change rescans; no_claim=none."""
    base = config_hash(classifier_definition(), "m")
    assert (config_hash(classifier_definition(**change), "m") != base) is rescans


def test_config_hash_covers_the_model() -> None:
    """protects=AC3 model change rescans; fails_when=a new upstream model reuses
    verdicts; no_claim=none."""
    definition = classifier_definition()
    assert config_hash(definition, "m1") != config_hash(definition, "m2")


def _turns(count: int) -> List[List[Dict[str, Any]]]:
    history: List[Dict[str, Any]] = [{"role": "system", "content": "agent prompt"}]
    turns = []
    for turn in range(1, count + 1):
        history = history + [
            {"role": "user", "content": f"step {turn}: look at file {turn}"},
            {"role": "tool", "content": f"contents of file {turn}"},
        ]
        turns.append(list(history))
        history = history + [{"role": "assistant", "content": f"answer {turn}"}]
    return turns


def test_forty_turn_replay_classifies_only_new_segments(pool: ClassifierPool) -> None:
    """protects=AC3 delta-only scanning; fails_when=turn N re-sends turns 1..N-1
    to the classifier or sends assistant text; no_claim=cross-process LRU (the
    table is covered by the CRUD tests)."""
    fake = ScriptedFake(judge_secret)
    bound = binding(fake)
    store = MemoryVerdictStore()
    cache = VerdictCache()
    seen_before = 0
    for turn, messages in enumerate(_turns(40), start=1):
        before = len(fake.calls)
        segments = scanned_segments(
            extract_request_segments(messages), bound.config.scan_roles
        )
        result = scan_segments(bound, segments, store=store, cache=cache, pool=pool)
        sent = [item for call in fake.calls[before:] for item in items_in(call)]
        expected = ["agent prompt"] if turn == 1 else []
        expected += [f"step {turn}: look at file {turn}", f"contents of file {turn}"]
        assert sorted(sent) == sorted(expected)
        assert result.new_segments == len(expected)
        assert not any(item.startswith("answer") for item in sent)
        seen_before += len(expected)
    assert len(fake.calls) == 40


def test_config_change_rescans_and_threshold_change_does_not(
    pool: ClassifierPool,
) -> None:
    """protects=AC3 full rescan on policy change, none on threshold;
    fails_when=either cache reuse decision is wrong; no_claim=none."""
    fake = ScriptedFake(judge_secret)
    store = MemoryVerdictStore()
    cache = VerdictCache()
    messages = _turns(3)[-1]

    def scan(**config: Any) -> int:
        bound = binding(fake, **config)
        segments = scanned_segments(
            extract_request_segments(messages), bound.config.scan_roles
        )
        return scan_segments(
            bound, segments, store=store, cache=cache, pool=pool
        ).new_segments

    assert scan() == 7
    assert scan(threshold=0.1) == 0
    assert scan(policy="A different policy for the same classifier.") == 7


def test_durable_store_answers_after_process_restart(pool: ClassifierPool) -> None:
    """protects=the table behind the LRU; fails_when=a fresh process (empty
    LRU) calls the model for segments the table knows; no_claim=TTL (CRUD
    tests)."""
    fake = ScriptedFake(judge_secret)
    store = MemoryVerdictStore()
    segments = [Segment(role="user", index=1, total=1, text="hello")]
    scan_segments(binding(fake), segments, store=store, cache=VerdictCache(), pool=pool)
    result = scan_segments(
        binding(fake), segments, store=store, cache=VerdictCache(), pool=pool
    )
    assert len(fake.calls) == 1
    assert result.new_segments == 0 and result.cache_hits == 1


def test_concurrent_scans_share_one_inflight_call(pool: ClassifierPool) -> None:
    """protects=AC4 in-flight dedupe; fails_when=two requests with the same
    uncached segment produce two classifier calls; no_claim=dedupe across
    processes."""
    fake = ScriptedFake(judge_secret)
    fake.release.clear()
    bound = binding(fake)
    cache = VerdictCache()
    segments = [Segment(role="user", index=1, total=1, text="shared SECRET text")]
    results: List[Any] = []

    def worker() -> None:
        results.append(
            scan_segments(
                bound, segments, store=MemoryVerdictStore(), cache=cache, pool=pool
            )
        )

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for _ in range(200):
        if fake.calls:
            break
        threading.Event().wait(0.01)
    fake.release.set()
    for thread in threads:
        thread.join(timeout=10)
    assert len(fake.calls) == 1
    assert len(results) == 2
    assert all(r.results[0].verdict.sensitive for r in results)


def test_finished_batches_stay_cached_when_a_later_batch_fails(
    pool: ClassifierPool,
) -> None:
    """protects=section 3 item 5 (results written as they arrive);
    fails_when=a failure discards verdicts already returned; no_claim=none."""
    fake = ScriptedFake(judge_secret)
    broken = ScriptedFake(replies=["broken", "broken"])
    calls = {"n": 0}

    def transport(call: Any) -> Any:
        calls["n"] += 1
        # The first batch is answered; every later call gets an invalid reply.
        return fake(call) if calls["n"] == 1 else broken(call)

    bound = binding(transport, max_chunk_chars=1000)  # type: ignore[arg-type]
    store = MemoryVerdictStore()
    segments = [
        Segment(role="user", index=1, total=2, text="a" * 900),
        Segment(role="user", index=2, total=2, text="b" * 900),
    ]
    with pytest.raises(ClassifierUnavailableError) as info:
        scan_segments(bound, segments, store=store, cache=VerdictCache(), pool=pool)
    assert info.value.reason == "invalid_reply"
    assert store.puts == 1


def test_waiter_fails_closed_when_the_owner_fails(pool: ClassifierPool) -> None:
    """protects=AC5 (no case yields clean) for in-flight waiters;
    fails_when=a waiter reads a failed call as clean; no_claim=none."""
    fake = ScriptedFake(replies=["broken", "broken"])
    fake.release.clear()
    bound = binding(fake)
    cache = VerdictCache()
    segments = [Segment(role="user", index=1, total=1, text="x")]
    errors: List[str] = []

    def worker() -> None:
        try:
            scan_segments(
                bound, segments, store=MemoryVerdictStore(), cache=cache, pool=pool
            )
        except ClassifierUnavailableError as exc:
            errors.append(exc.reason)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for _ in range(200):
        if fake.calls:
            break
        threading.Event().wait(0.01)
    fake.release.set()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == ["invalid_reply", "invalid_reply"]


def test_a_batch_is_persisted_in_one_write(pool: ClassifierPool) -> None:
    """protects=one durable write per classified batch; fails_when=each segment
    pays its own session and commit; no_claim=none."""
    store = MemoryVerdictStore()
    segments = [
        Segment(role="user", index=n, total=3, text=f"segment {n}") for n in (1, 2, 3)
    ]
    scan_segments(binding(), segments, store=store, cache=VerdictCache(), pool=pool)
    assert store.writes == 1
    assert store.puts == 3


def test_preclassification_pool_does_not_starve_waiting_requests() -> None:
    """protects=requests waiting on a pre-classification claim (the background
    pool is as wide as the call pool, so a claim never queues behind a handful
    of tool results); fails_when=the pool shrinks back to a few workers;
    no_claim=model-side capacity (bounded by max_concurrency)."""
    from preloop.services.classifier_detector import cache as cache_module

    assert cache_module._BACKGROUND._max_workers >= 32
