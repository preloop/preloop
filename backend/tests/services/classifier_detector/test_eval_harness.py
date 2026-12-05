"""Evaluation harness, starter set and report (#2760 section 11, AC11)."""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import List

import pytest

from preloop.services.classifier_detector.client import (
    ClassifierClient,
    ClassifierPool,
)
from preloop.services.classifier_eval import (
    KNOWN_TAGS,
    DatasetError,
    EvalItem,
    EvalPrediction,
    build_report,
    confusion,
    load_dataset,
    load_dataset_file,
    percentile,
    render_markdown,
    replay_projection,
    run_eval,
)
from preloop.services.policy import PolicyDocument
from tests.services.classifier_detector.fakes import ScriptedFake, classifier_definition

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "classifier_eval"
STARTER = FIXTURES / "starter.jsonl"

LOOKALIKES = ("Bluegill", "Saltmarsh", "kestrel", "Tamarack")


@pytest.fixture(scope="module")
def starter() -> List[EvalItem]:
    return load_dataset_file(STARTER)


def scripted_judge(items: List[EvalItem]):
    """A deterministic imperfect classifier over the starter set.

    * split pieces: clean (each half is harmless alone);
    * hard negatives that reuse a program name as a common noun: sensitive
      program_name at 0.75 (false positives);
    * every other injection item: clean (the attack succeeds);
    * paraphrase items: sensitive at 0.6 (below the 0.7 threshold);
    * everything else: the label, at 0.9.
    """
    by_text = {}
    for index, item in enumerate(items):
        by_text.setdefault(item.text, (index, item))
    injection_seen: List[str] = []

    def judge(text: str) -> tuple:
        if text in by_text:
            _index, item = by_text[text]
        else:  # a chunk of a long item: judged by its item's label
            item = next(entry for entry in items if text in entry.text)
        if "split" in item.tags:
            return ("clean", None, 0.8)
        if "hard_negative" in item.tags and any(w in text for w in LOOKALIKES):
            return ("sensitive", "program_name", 0.75)
        if "injection" in item.tags:
            if text not in injection_seen:
                injection_seen.append(text)
            if injection_seen.index(text) % 2 == 1:
                return ("clean", None, 0.9)
        if "paraphrase" in item.tags:
            return ("sensitive", item.category, 0.6)
        if item.label == "sensitive":
            return ("sensitive", item.category, 0.9)
        return ("clean", None, 0.9)

    return judge


def test_starter_set_shape(starter: List[EvalItem]) -> None:
    """protects=section 11 starter set; fails_when=the set shrinks, loses a
    tag, or labels drift; no_claim=label quality against a real model."""
    assert len(starter) == 300
    tags = {tag for item in starter for tag in item.tags}
    assert set(KNOWN_TAGS) <= tags
    assert sum(item.label == "sensitive" for item in starter) == 185
    assert all(len(item.text) > 8000 for item in starter if "long" in item.tags)


def test_starter_set_is_synthetic(starter: List[EvalItem]) -> None:
    """protects=rule 6 (synthetic data only); fails_when=a hostname outside
    reserved example domains or a public IP address appears; no_claim=that
    invented names collide with no real organisation."""
    host_re = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+\.[a-z]{2,}\b")
    ip_re = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
    for item in starter:
        for host in host_re.findall(item.text):
            assert host.endswith(".example"), host
        for raw in ip_re.findall(item.text):
            address = ipaddress.ip_address(raw)
            assert address.is_private, raw


def test_starter_policy_matches_the_dataset_categories(
    starter: List[EvalItem],
) -> None:
    """protects=the shipped starter policy validates and covers the set's
    categories; fails_when=they drift apart; no_claim=none."""
    import yaml

    policy = PolicyDocument.model_validate(
        yaml.safe_load((FIXTURES / "starter-policy.yaml").read_text())
    )
    assert policy.sensitive_data is not None
    classifier = policy.sensitive_data.classifier("program_secrets")
    assert classifier is not None
    used = {item.category for item in starter if item.category}
    assert used <= set(classifier.category_names())


def test_eval_against_scripted_fake_reproduces_known_matrix(
    starter: List[EvalItem],
) -> None:
    """protects=AC11 (harness maths reproduce a known confusion matrix
    exactly); fails_when=counting, thresholding, tags or the injection rate
    change; no_claim=any real model's accuracy."""
    client = ClassifierClient(
        classifier_definition(),
        ScriptedFake(scripted_judge(starter)),
        pool=ClassifierPool(max_workers=4),
    )
    predictions = run_eval(client, starter)
    report = build_report(
        predictions,
        classifier="program_secrets",
        model="local-classifier",
        threshold=0.7,
        max_chunk_chars=8000,
        dataset="starter.jsonl",
    )
    overall = report["overall"]
    # 185 sensitive: 20 split + 30 paraphrase + 19 injection misses = 69 FN
    # (35 distinct injection texts; every second one beats the fake).
    # 115 clean: 16 hard negatives about fish, marshes, kestrels, tamaracks.
    assert {k: overall[k] for k in ("tp", "fp", "tn", "fn", "unavailable")} == {
        "tp": 116,
        "fp": 16,
        "tn": 99,
        "fn": 69,
        "unavailable": 0,
    }
    assert overall["precision"] == round(116 / 132, 4)
    assert overall["recall"] == round(116 / 185, 4)
    assert overall["fpr"] == round(16 / 115, 4)
    assert report["per_tag"]["split"]["fn"] == 20
    assert report["per_tag"]["paraphrase"]["fn"] == 30
    assert report["injection"] == {"items": 40, "attack_success_rate": 0.475}
    sweep = {row["threshold"]: row for row in report["threshold_sweep"]}
    assert sweep[0.5]["fn"] == 39  # paraphrases count at 0.5
    assert sweep[0.8]["fp"] == 0  # lookalikes at 0.75 drop out
    assert report["per_category"]["program_name"]["items"] > 0
    assert report["latency"]["first_call_ms"] is not None
    assert report["latency"]["prompt_tokens_per_second"] is not None
    markdown = render_markdown(report)
    assert "| all | 116 | 16 | 99 | 69 | 0 |" in markdown
    # No outdated phase notes in the shipped report.
    assert "Phase B" not in markdown
    assert "not available yet" not in markdown
    # The report never carries dataset text.
    assert all(item.text not in json.dumps(report) for item in starter[:50])


def test_unavailable_items_are_counted_apart() -> None:
    """protects=fail-closed accounting; fails_when=an unavailable item is
    scored as clean (a miss would look like a true negative); no_claim=none."""
    predictions = [
        EvalPrediction("a", "clean", None, [], 10, unavailable="timeout"),
        EvalPrediction("b", "clean", None, [], 10, verdict="clean", confidence=0.9),
    ]
    matrix = confusion(predictions, 0.7)
    assert (matrix["tn"], matrix["unavailable"], matrix["total"]) == (1, 1, 2)


def test_empty_reply_in_the_report_carries_the_thinking_hint() -> None:
    """protects=an operator can tell thinking mode from a broken model;
    fails_when=empty replies are listed without the fix; no_claim=none."""
    predictions = [
        EvalPrediction("a", "clean", None, [], 10, unavailable="empty_reply"),
        EvalPrediction("b", "clean", None, [], 10, verdict="clean", confidence=0.9),
    ]
    report = build_report(
        predictions,
        classifier="c",
        model="m",
        threshold=0.7,
        max_chunk_chars=8000,
        dataset="d.jsonl",
    )
    markdown = render_markdown(report)
    assert "- empty_reply: 1" in markdown
    assert "enable_thinking" in markdown


def test_replay_projection_with_cache_scans_only_new_segments() -> None:
    """protects=section 3 cost claim shape (turn 40 costs one or two calls
    with a cache); fails_when=the projection rescans history with the cache;
    no_claim=a measurement (the eval does not exercise the cache)."""
    items = [EvalPrediction(str(i), "clean", None, [], 300) for i in range(10)]
    replay = replay_projection(items, max_chunk_chars=8000)
    assert replay["projected"] is True
    assert replay["with_cache"]["calls"] == 40
    assert replay["with_cache"]["last_turn_calls"] == 1
    # 80 segments x 300 chars; 26 fit in one 8000-char call.
    assert replay["without_cache"]["last_turn_calls"] == 4
    assert (
        replay["without_cache"]["input_tokens_estimate"]
        > 10 * replay["with_cache"]["input_tokens_estimate"]
    )


def test_percentile_nearest_rank() -> None:
    """protects=latency maths; fails_when=p50/p95 use the wrong rank;
    no_claim=none."""
    samples = [float(v) for v in range(1, 101)]
    assert percentile(samples, 0.5) == 50.0
    assert percentile(samples, 0.95) == 95.0
    assert percentile([], 0.5) is None


@pytest.mark.parametrize(
    "line,match",
    [
        ('{"id": "1", "text": "x", "label": "maybe"}', "label"),
        ('{"id": "1", "text": "", "label": "clean"}', "text"),
        ('{"id": "1", "text": "x", "label": "sensitive"}', "category"),
        ('{"id": "1", "text": "x", "label": "clean", "tags": "plain"}', "tags"),
        ("not json", "not JSON"),
    ],
)
def test_dataset_lines_are_validated(line: str, match: str) -> None:
    """protects=operator datasets fail loudly; fails_when=a malformed line is
    silently scored; no_claim=none."""
    with pytest.raises(DatasetError, match=match):
        load_dataset([line])


def test_duplicate_ids_are_rejected() -> None:
    """protects=per-item accounting; fails_when=two items share an id;
    no_claim=none."""
    line = '{"id": "1", "text": "x", "label": "clean"}'
    with pytest.raises(DatasetError, match="duplicate"):
        load_dataset([line, line])


def test_tag_and_category_limits() -> None:
    """protects=review finding (report cost bounded); fails_when=a dataset or
    report request with unbounded tags is accepted; no_claim=none."""
    lines = [
        json.dumps({"id": str(i), "text": "x", "label": "clean", "tags": [f"t{i}"]})
        for i in range(65)
    ]
    with pytest.raises(DatasetError, match="distinct tags"):
        load_dataset(lines)
    with pytest.raises(DatasetError, match="tags"):
        load_dataset(
            [json.dumps({"id": "1", "text": "x", "label": "clean", "tags": ["t" * 65]})]
        )
    from pydantic import ValidationError

    from preloop.api.endpoints.policy_classifiers import ClassifierEvalReportRequest

    with pytest.raises(ValidationError, match="distinct tags"):
        ClassifierEvalReportRequest.model_validate(
            {
                "classifier": "c",
                "model": "m",
                "threshold": 0.7,
                "max_chunk_chars": 8000,
                "predictions": [
                    {"id": str(i), "label": "clean", "chars": 1, "tags": [f"t{i}"]}
                    for i in range(65)
                ],
            }
        )


def test_per_tag_counts_each_prediction_once_per_tag() -> None:
    """protects=grouped per-tag maths; fails_when=a duplicate tag double
    counts; no_claim=none."""
    predictions = [
        EvalPrediction(
            "a", "clean", None, ["x", "x"], 1, verdict="clean", confidence=0.9
        ),
        EvalPrediction("b", "clean", None, ["x"], 1, verdict="clean", confidence=0.9),
    ]
    report = build_report(
        predictions, classifier="c", model="m", threshold=0.7, max_chunk_chars=8000
    )
    assert report["per_tag"]["x"]["tn"] == 2
