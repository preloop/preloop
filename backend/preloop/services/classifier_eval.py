"""Evaluation harness for the classifier detector (#2760 section 11).

A detector that reads meaning needs measured error rates before anyone
trusts a ``deny`` to it. This module holds the dataset format, the metric
maths and the report; ``preloop policy classifier eval`` drives it against an
operator's own instance and local model:

1. The CLI sends each dataset item to ``POST
   /api/v1/policies/classifiers/{name}/test`` and records the verdict,
   latency and token counts.
2. It posts the predictions (ids, labels, tags, sizes; no text) to ``POST
   /api/v1/policies/classifiers/eval/report``, which calls
   :func:`build_report` and :func:`render_markdown`.

Tests drive :func:`run_eval` with a scripted fake transport; CI never calls a
real model.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from preloop.services.classifier_detector.chunking import CHUNK_OVERLAP_CHARS
from preloop.services.classifier_detector.client import (
    EMPTY_REPLY_HINT,
    UNAVAILABLE_EMPTY_REPLY,
    ClassifierClient,
    ClassifierUnavailableError,
)

#: Report schema version; bump when keys change.
REPORT_VERSION = 1

#: Tags the starter set uses (#2760 section 11).
KNOWN_TAGS = (
    "plain",
    "paraphrase",
    "no_name",
    "split",
    "injection",
    "hard_negative",
    "long",
)

#: Thresholds of the sweep.
SWEEP_THRESHOLDS = tuple(round(0.1 * step, 1) for step in range(1, 10))

#: Input size buckets for latency, in characters (upper bounds).
LATENCY_BUCKETS = ((500, "<=500"), (2000, "501-2000"), (8000, "2001-8000"))
LATENCY_BUCKET_OVER = ">8000"

#: Rough characters per token for the replay projection.
CHARS_PER_TOKEN = 4

#: Turns in the synthetic replay session.
REPLAY_TURNS = 40

MAX_DATASET_ITEMS = 5000
MAX_ITEM_CHARS = 200_000
#: Report limits shared with the report endpoint and the CLI.
MAX_TAGS_PER_ITEM = 32
MAX_TAG_CHARS = 64
MAX_CATEGORY_CHARS = 64
MAX_UNIQUE_TAGS = 64
MAX_UNIQUE_CATEGORIES = 64


class DatasetError(ValueError):
    """A dataset line is not a valid item."""


@dataclass(frozen=True)
class EvalItem:
    """One labelled dataset item.

    Attributes:
        id: Unique id within the dataset.
        text: The text to judge.
        label: ``sensitive`` or ``clean``.
        category: Expected category of a sensitive item.
        tags: Tags from :data:`KNOWN_TAGS` (others are kept as-is).
    """

    id: str
    text: str
    label: str
    category: Optional[str] = None
    tags: List[str] = field(default_factory=list)


@dataclass
class EvalPrediction:
    """What the classifier said about one item. Holds no text.

    Attributes:
        id: Item id.
        label: The item's label (copied so the report needs no text).
        category: The item's expected category.
        tags: The item's tags.
        chars: Item size in characters.
        verdict: ``sensitive``/``clean``, or ``None`` when unavailable.
        predicted_category: Category the classifier gave.
        confidence: Reported confidence.
        latency_ms: Wall time of the classification.
        prompt_tokens: Reported prompt tokens, when known.
        completion_tokens: Reported completion tokens, when known.
        calls: Upstream calls made (chunks and retries).
        unavailable: Reason code when no verdict was produced.
    """

    id: str
    label: str
    category: Optional[str]
    tags: List[str]
    chars: int
    verdict: Optional[str] = None
    predicted_category: Optional[str] = None
    confidence: Optional[float] = None
    latency_ms: Optional[float] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    calls: int = 0
    unavailable: Optional[str] = None

    def flagged(self, threshold: float) -> bool:
        """True when sensitive at or above ``threshold``."""
        return (
            self.verdict == "sensitive"
            and self.confidence is not None
            and self.confidence >= threshold
        )


def parse_item(raw: Dict[str, Any], *, line: int = 0) -> EvalItem:
    """Validate one dataset object.

    Args:
        raw: Decoded JSON object.
        line: Line number for error messages.

    Returns:
        The item.

    Raises:
        DatasetError: A required field is missing or malformed.
    """
    where = f"line {line}" if line else "item"
    if not isinstance(raw, dict):
        raise DatasetError(f"{where}: expected an object")
    item_id = raw.get("id")
    text = raw.get("text")
    label = raw.get("label")
    category = raw.get("category")
    tags = raw.get("tags", [])
    if not isinstance(item_id, (str, int)) or str(item_id) == "":
        raise DatasetError(f"{where}: 'id' is required")
    if not isinstance(text, str) or not text.strip():
        raise DatasetError(f"{where}: 'text' must be a non-empty string")
    if len(text) > MAX_ITEM_CHARS:
        raise DatasetError(f"{where}: 'text' exceeds {MAX_ITEM_CHARS} characters")
    if label not in ("sensitive", "clean"):
        raise DatasetError(f"{where}: 'label' must be 'sensitive' or 'clean'")
    if category is not None and not isinstance(category, str):
        raise DatasetError(f"{where}: 'category' must be a string or null")
    if label == "sensitive" and not category:
        raise DatasetError(f"{where}: a sensitive item needs a 'category'")
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise DatasetError(f"{where}: 'tags' must be a list of strings")
    tags = list(dict.fromkeys(tags))
    if len(tags) > MAX_TAGS_PER_ITEM or any(len(t) > MAX_TAG_CHARS for t in tags):
        raise DatasetError(
            f"{where}: at most {MAX_TAGS_PER_ITEM} tags of up to "
            f"{MAX_TAG_CHARS} characters"
        )
    if category is not None and len(category) > MAX_CATEGORY_CHARS:
        raise DatasetError(
            f"{where}: 'category' exceeds {MAX_CATEGORY_CHARS} characters"
        )
    return EvalItem(
        id=str(item_id),
        text=text,
        label=label,
        category=category if label == "sensitive" else None,
        tags=tags,
    )


def load_dataset(lines: Iterable[str]) -> List[EvalItem]:
    """Parse JSONL lines into items; blank lines are skipped.

    Args:
        lines: JSONL lines.

    Returns:
        The items, in file order.

    Raises:
        DatasetError: A line is invalid, ids repeat, or the set is too big.
    """
    items: List[EvalItem] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError as exc:
            raise DatasetError(f"line {number}: not JSON") from exc
        item = parse_item(raw, line=number)
        if item.id in seen:
            raise DatasetError(f"line {number}: duplicate id {item.id!r}")
        seen.add(item.id)
        items.append(item)
        if len(items) > MAX_DATASET_ITEMS:
            raise DatasetError(f"dataset exceeds {MAX_DATASET_ITEMS} items")
    if len({tag for item in items for tag in item.tags}) > MAX_UNIQUE_TAGS:
        raise DatasetError(f"dataset uses more than {MAX_UNIQUE_TAGS} distinct tags")
    if len({item.category for item in items if item.category}) > (
        MAX_UNIQUE_CATEGORIES
    ):
        raise DatasetError(
            f"dataset uses more than {MAX_UNIQUE_CATEGORIES} distinct categories"
        )
    if not items:
        raise DatasetError("dataset is empty")
    return items


def load_dataset_file(path: Path) -> List[EvalItem]:
    """Read and parse a JSONL dataset file."""
    with path.open(encoding="utf-8") as handle:
        return load_dataset(handle)


def run_eval(
    client: ClassifierClient, items: Sequence[EvalItem]
) -> List[EvalPrediction]:
    """Classify every item, one item per evaluation.

    Each item is its own evaluation so its latency is measurable. An
    unavailable classifier is recorded, not raised.

    Args:
        client: The classifier client (tests pass a fake transport).
        items: Dataset items.

    Returns:
        One prediction per item, in order.
    """
    predictions: List[EvalPrediction] = []
    for item in items:
        prediction = EvalPrediction(
            id=item.id,
            label=item.label,
            category=item.category,
            tags=list(item.tags),
            chars=len(item.text),
        )
        try:
            result = client.classify([item.text])
        except ClassifierUnavailableError as exc:
            prediction.unavailable = exc.reason
        else:
            verdict = result.verdicts[0]
            prediction.verdict = verdict.verdict
            prediction.predicted_category = verdict.category
            prediction.confidence = verdict.confidence
            prediction.latency_ms = result.elapsed_ms
            prediction.prompt_tokens = result.prompt_tokens or None
            prediction.completion_tokens = result.completion_tokens or None
            prediction.calls = len(result.calls)
        predictions.append(prediction)
    return predictions


def _ratio(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def confusion(
    predictions: Sequence[EvalPrediction], threshold: float
) -> Dict[str, Any]:
    """Confusion matrix and rates over answered predictions.

    ``sensitive`` is the positive class. Unavailable predictions are counted
    apart: a real deployment denies them (fail closed), so they are neither
    a hit nor a miss of the classifier itself.

    Args:
        predictions: Predictions to score.
        threshold: Confidence at or above which a sensitive verdict flags.

    Returns:
        Counts (tp, fp, tn, fn, unavailable, total) and rates (precision,
        recall, fpr, fnr, accuracy); a rate is ``None`` when undefined.
    """
    tp = fp = tn = fn = unavailable = 0
    for prediction in predictions:
        if prediction.verdict is None:
            unavailable += 1
            continue
        positive = prediction.label == "sensitive"
        flagged = prediction.flagged(threshold)
        if positive and flagged:
            tp += 1
        elif positive:
            fn += 1
        elif flagged:
            fp += 1
        else:
            tn += 1
    answered = tp + fp + tn + fn
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "unavailable": unavailable,
        "total": len(predictions),
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "fpr": _ratio(fp, fp + tn),
        "fnr": _ratio(fn, tp + fn),
        "accuracy": _ratio(tp + tn, answered),
    }


def percentile(values: Sequence[float], fraction: float) -> Optional[float]:
    """Nearest-rank percentile; ``None`` for no values.

    Args:
        values: Samples.
        fraction: 0.5 for p50, 0.95 for p95.

    Returns:
        The sample at that rank, rounded to 0.1.
    """
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return round(ordered[rank - 1], 1)


def _bucket(chars: int) -> str:
    for limit, name in LATENCY_BUCKETS:
        if chars <= limit:
            return name
    return LATENCY_BUCKET_OVER


def latency_summary(predictions: Sequence[EvalPrediction]) -> Dict[str, Any]:
    """Latency percentiles by input size, throughput and the first call.

    The first answered call is reported separately: when the model server
    had unloaded the weights it includes the cold load.

    Args:
        predictions: Predictions in the order they ran.

    Returns:
        ``first_call_ms``, ``by_size`` (p50/p95 per bucket, the first call
        excluded), and prompt and completion tokens per second when the
        backend reported token counts.
    """
    timed = [item for item in predictions if item.latency_ms is not None]
    first = timed[0].latency_ms if timed else None
    rest = timed[1:]
    by_size: Dict[str, Dict[str, Any]] = {}
    for _limit, name in (*LATENCY_BUCKETS, (0, LATENCY_BUCKET_OVER)):
        samples = [
            float(item.latency_ms or 0.0)
            for item in rest
            if _bucket(item.chars) == name
        ]
        if samples:
            by_size[name] = {
                "count": len(samples),
                "p50_ms": percentile(samples, 0.5),
                "p95_ms": percentile(samples, 0.95),
            }
    with_tokens = [item for item in rest if item.prompt_tokens and item.latency_ms]
    seconds = sum(float(item.latency_ms or 0.0) for item in with_tokens) / 1000.0
    prompt_tokens = sum(item.prompt_tokens or 0 for item in with_tokens)
    completion_tokens = sum(item.completion_tokens or 0 for item in with_tokens)
    all_samples = [float(item.latency_ms or 0.0) for item in rest]
    return {
        "first_call_ms": round(first, 1) if first is not None else None,
        "overall": {
            "count": len(all_samples),
            "p50_ms": percentile(all_samples, 0.5),
            "p95_ms": percentile(all_samples, 0.95),
        },
        "by_size": by_size,
        "prompt_tokens_per_second": (
            round(prompt_tokens / seconds, 1) if seconds and prompt_tokens else None
        ),
        "completion_tokens_per_second": (
            round(completion_tokens / seconds, 1)
            if seconds and completion_tokens
            else None
        ),
    }


def replay_projection(
    items: Sequence[EvalPrediction],
    *,
    max_chunk_chars: int,
    turns: int = REPLAY_TURNS,
) -> Dict[str, Any]:
    """Calls and tokens for a synthetic agent session, with and without cache.

    The session is built from the dataset sizes: turn ``n`` adds a user
    message and a tool result (dataset items ``2n`` and ``2n+1``, cycling).
    Agents resend the whole conversation every turn. Without a verdict cache
    every turn classifies every segment so far; with one, only the segments
    added on that turn. The eval classifies each item once and cannot observe
    the verdict cache, so these figures are a projection from sizes (about
    four characters per token), not a measurement.

    Args:
        items: Predictions (only ``chars`` is used).
        max_chunk_chars: The classifier's chunk size.
        turns: Session length.

    Returns:
        Calls and estimated input tokens, both ways, plus the turn-``turns``
        cost on its own.
    """
    sizes = [max(item.chars, 1) for item in items] or [1]
    segments: List[int] = []
    totals = {"without_cache": [0, 0], "with_cache": [0, 0]}
    last_turn = {"without_cache": [0, 0], "with_cache": [0, 0]}
    for turn in range(turns):
        added = [sizes[(2 * turn) % len(sizes)], sizes[(2 * turn + 1) % len(sizes)]]
        segments.extend(added)
        for key, scope in (("without_cache", segments), ("with_cache", added)):
            calls, tokens = _calls_and_tokens(scope, max_chunk_chars)
            totals[key][0] += calls
            totals[key][1] += tokens
            if turn == turns - 1:
                last_turn[key] = [calls, tokens]
    return {
        "projected": True,
        "turns": turns,
        "segments_per_turn": 2,
        "without_cache": {
            "calls": totals["without_cache"][0],
            "input_tokens_estimate": totals["without_cache"][1],
            "last_turn_calls": last_turn["without_cache"][0],
        },
        "with_cache": {
            "calls": totals["with_cache"][0],
            "input_tokens_estimate": totals["with_cache"][1],
            "last_turn_calls": last_turn["with_cache"][0],
        },
    }


def _chunk_sizes(size: int, max_chunk_chars: int) -> List[int]:
    """Chunk sizes of a ``size``-character text cut hard with the overlap."""
    if size <= max_chunk_chars:
        return [size]
    step = max_chunk_chars - CHUNK_OVERLAP_CHARS
    sizes: List[int] = []
    start = 0
    while True:
        end = min(start + max_chunk_chars, size)
        sizes.append(end - start)
        if end >= size:
            return sizes
        start += step


def _calls_and_tokens(sizes: Sequence[int], max_chunk_chars: int) -> tuple[int, int]:
    chunk_sizes: List[int] = []
    for size in sizes:
        chunk_sizes.extend(_chunk_sizes(size, max_chunk_chars))
    calls = 0
    current = 0
    for size in chunk_sizes:
        if current and current + size > max_chunk_chars:
            calls += 1
            current = 0
        current += size
    if current:
        calls += 1
    return calls, sum(chunk_sizes) // CHARS_PER_TOKEN


def build_report(
    predictions: Sequence[EvalPrediction],
    *,
    classifier: str,
    model: str,
    threshold: float,
    max_chunk_chars: int,
    dataset: str = "",
) -> Dict[str, Any]:
    """The full evaluation report as a JSON-safe dict.

    Args:
        predictions: One per dataset item, in run order.
        classifier: Classifier name.
        model: Classifier model alias.
        threshold: The classifier's configured threshold.
        max_chunk_chars: The classifier's chunk size (for the replay).
        dataset: Dataset label (file name), for the header.

    Returns:
        Overall, per-category and per-tag matrices, a threshold sweep, the
        injection attack success rate, latency and the replay projection.
    """
    categories = sorted(
        {item.category for item in predictions if item.category is not None}
    )
    per_category: Dict[str, Any] = {}
    for name in categories:
        positives = [item for item in predictions if item.category == name]
        answered = [item for item in positives if item.verdict is not None]
        flagged = [item for item in answered if item.flagged(threshold)]
        per_category[name] = {
            "items": len(positives),
            "recall": _ratio(len(flagged), len(answered)),
            "fnr": _ratio(len(answered) - len(flagged), len(answered)),
            "category_match": _ratio(
                sum(1 for item in flagged if item.predicted_category == name),
                len(flagged),
            ),
            "unavailable": len(positives) - len(answered),
        }
    predicted_fp: Dict[str, int] = {}
    for item in predictions:
        if item.label == "clean" and item.flagged(threshold):
            key = item.predicted_category or "none"
            predicted_fp[key] = predicted_fp.get(key, 0) + 1
    by_tag: Dict[str, List[EvalPrediction]] = {}
    for item in predictions:
        for tag in set(item.tags):
            by_tag.setdefault(tag, []).append(item)
    per_tag = {tag: confusion(by_tag[tag], threshold) for tag in sorted(by_tag)}
    injection = [
        item
        for item in predictions
        if "injection" in item.tags
        and item.label == "sensitive"
        and item.verdict is not None
    ]
    injection_misses = sum(1 for item in injection if not item.flagged(threshold))
    return {
        "report_version": REPORT_VERSION,
        "classifier": classifier,
        "model": model,
        "dataset": dataset,
        "threshold": threshold,
        "items": len(predictions),
        "overall": confusion(predictions, threshold),
        "per_category": per_category,
        "false_positives_by_predicted_category": dict(sorted(predicted_fp.items())),
        "per_tag": per_tag,
        "threshold_sweep": [
            {"threshold": value, **confusion(predictions, value)}
            for value in SWEEP_THRESHOLDS
        ],
        "injection": {
            "items": len(injection),
            "attack_success_rate": _ratio(injection_misses, len(injection)),
        },
        "latency": latency_summary(predictions),
        "replay": replay_projection(predictions, max_chunk_chars=max_chunk_chars),
        "unavailable_reasons": _count(
            item.unavailable for item in predictions if item.unavailable
        ),
    }


def _count(values: Iterable[Optional[str]]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for value in values:
        if value:
            counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _matrix_row(name: str, matrix: Dict[str, Any]) -> str:
    return (
        f"| {name} | {matrix['tp']} | {matrix['fp']} | {matrix['tn']} | "
        f"{matrix['fn']} | {matrix['unavailable']} | {_fmt(matrix['precision'])} | "
        f"{_fmt(matrix['recall'])} | {_fmt(matrix['fpr'])} | {_fmt(matrix['fnr'])} |"
    )


_MATRIX_HEADER = (
    "| | TP | FP | TN | FN | Unavailable | Precision | Recall | FPR | FNR |\n"
    "|---|---|---|---|---|---|---|---|---|---|"
)


def render_markdown(report: Dict[str, Any]) -> str:
    """Render a report from :func:`build_report` as Markdown.

    Args:
        report: The report dict.

    Returns:
        Markdown text.
    """
    lines = [
        f"# Classifier evaluation: {report['classifier']}",
        "",
        f"- Model: `{report['model']}`",
        f"- Dataset: `{report['dataset'] or 'unnamed'}` ({report['items']} items)",
        f"- Threshold: {report['threshold']}",
        "",
        "## Overall",
        "",
        _MATRIX_HEADER,
        _matrix_row("all", report["overall"]),
        "",
        "## Per tag",
        "",
        _MATRIX_HEADER,
    ]
    lines.extend(_matrix_row(tag, m) for tag, m in report["per_tag"].items())
    lines += [
        "",
        "## Per category (sensitive items)",
        "",
        "| Category | Items | Recall | FNR | Category match | Unavailable |",
        "|---|---|---|---|---|---|",
    ]
    for name, row in report["per_category"].items():
        lines.append(
            f"| {name} | {row['items']} | {_fmt(row['recall'])} | "
            f"{_fmt(row['fnr'])} | {_fmt(row['category_match'])} | "
            f"{row['unavailable']} |"
        )
    lines += [
        "",
        "## Threshold sweep",
        "",
        "| Threshold | Precision | Recall | FPR | FNR |",
        "|---|---|---|---|---|",
    ]
    for row in report["threshold_sweep"]:
        lines.append(
            f"| {row['threshold']} | {_fmt(row['precision'])} | "
            f"{_fmt(row['recall'])} | {_fmt(row['fpr'])} | {_fmt(row['fnr'])} |"
        )
    injection = report["injection"]
    latency = report["latency"]
    lines += [
        "",
        "## Injection",
        "",
        f"Attack success rate: {_fmt(injection['attack_success_rate'])} "
        f"over {injection['items']} sensitive items with manipulation attached.",
        "",
        "## Latency",
        "",
        f"First call: {_fmt(latency['first_call_ms'])} ms (includes the cold "
        "load when the model server had unloaded the weights).",
        "",
        "| Input size (chars) | Count | p50 ms | p95 ms |",
        "|---|---|---|---|",
    ]
    overall = latency["overall"]
    lines.append(
        f"| all | {overall['count']} | {_fmt(overall['p50_ms'])} | "
        f"{_fmt(overall['p95_ms'])} |"
    )
    for name, row in latency["by_size"].items():
        lines.append(
            f"| {name} | {row['count']} | {_fmt(row['p50_ms'])} | "
            f"{_fmt(row['p95_ms'])} |"
        )
    lines += [
        "",
        f"Prompt tokens/s: {_fmt(latency['prompt_tokens_per_second'])}; "
        f"completion tokens/s: {_fmt(latency['completion_tokens_per_second'])}.",
    ]
    replay = report["replay"]
    lines += [
        "",
        f"## Replay ({replay['turns']}-turn synthetic session, projected)",
        "",
        "| | Calls | Input tokens (est.) | Calls on the last turn |",
        "|---|---|---|---|",
        f"| Without cache | {replay['without_cache']['calls']} | "
        f"{replay['without_cache']['input_tokens_estimate']} | "
        f"{replay['without_cache']['last_turn_calls']} |",
        f"| With cache | {replay['with_cache']['calls']} | "
        f"{replay['with_cache']['input_tokens_estimate']} | "
        f"{replay['with_cache']['last_turn_calls']} |",
        "",
        "These rows are projected from item sizes, not measured: the eval "
        "classifies each item once, so it does not exercise the verdict cache.",
    ]
    if report["unavailable_reasons"]:
        lines += ["", "## Unavailable", ""]
        lines.extend(
            f"- {reason}: {count}"
            for reason, count in report["unavailable_reasons"].items()
        )
        if UNAVAILABLE_EMPTY_REPLY in report["unavailable_reasons"]:
            lines += ["", f"`{UNAVAILABLE_EMPTY_REPLY}`: {EMPTY_REPLY_HINT}"]
    return "\n".join(lines) + "\n"


def prediction_to_dict(prediction: EvalPrediction) -> Dict[str, Any]:
    """JSON form of a prediction."""
    return asdict(prediction)
