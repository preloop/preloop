"""Table-driven tests for the shared sensitive-data detector library (#1121).

Every fixture is synthetic: documented test numbers (Visa 4111..., the IBAN
registry example, RFC 5737 addresses) or values built to pass or fail the
public checksum.
"""

from __future__ import annotations

import os
import random
import re
import statistics
import sys
import time
import uuid
from types import SimpleNamespace

import pytest

from preloop.services.sensitive_data.detectors import (
    BUILTIN_TYPE_IDS,
    CUSTOM_PATTERN_TIMEOUT_SECONDS,
    CustomPattern,
    DetectorConfig,
    DetectorTimeoutError,
    KeywordList,
    Match,
    UnsafePatternError,
    compile_keyword_pattern,
    compile_safe_regex,
    detect,
    list_types,
    register_detector,
    reset_detectors,
    resolve_overlaps,
    types_found,
)


def _types(text: str, *selected: str, **config) -> list[str]:
    cfg = DetectorConfig(types=tuple(selected) or None, **config)
    return types_found(detect(text, cfg))


POSITIVE_CASES = [
    ("email", "Contact alice@example.com for the report."),
    ("email", "mail: first.last+tag@sub.example.co.uk"),
    ("phone", "call (415) 555-2671 today"),
    ("phone", "E.164: +14155552671"),
    ("phone", "UK: +44 20 7946 0958"),
    ("phone", "DE national: 030 1234567"),
    ("phone", "FR national: 06 12 34 56 78"),
    ("credit_card", "card 4111 1111 1111 1111"),
    ("credit_card", "amex 3782-822463-10005"),
    ("iban", "IBAN DE89 3704 0044 0532 0130 00"),
    ("iban", "GB82WEST12345698765432"),
    ("ip_address", "host 203.0.113.7 responded"),
    ("ip_address", "v6 2001:db8::1 responded"),
    ("ip_address", "v6 full 2001:0db8:85a3:0000:0000:8a2e:0370:7334"),
    ("date_of_birth", "DOB: 1980-05-01"),
    ("date_of_birth", "born on 12 March 1975"),
    ("date_of_birth", "Geburtsdatum 01.05.1980"),
    ("date_of_birth", "03/04/1990 (date of birth)"),
    ("national_id", "SSN 123-45-6789"),
    ("national_id", "Steuer-ID 36574261809"),
    ("national_id", "NINO AB 12 34 56 C"),
    ("national_id", "NIR 2 55 08 14 168 025 38"),
    ("national_id", "BSN 123456782"),
    ("medical_record_number", "MRN: 00123456"),
    ("medical_record_number", "Patient ID AB-12345"),
    ("person_name", "patient: Jane Doe"),
    ("person_name", "Dr. Alice Smith attended"),
    ("person_name", "Name: Jean-Luc Picard"),
]

NEGATIVE_CASES = [
    ("email", "no at sign here example.com"),
    ("phone", "order number 12345"),
    ("phone", "year 2024 and 1999"),
    ("credit_card", "card 4111 1111 1111 1112"),  # fails Luhn
    ("credit_card", "1234567890123"),  # 13 digits, not Luhn
    ("iban", "DE89 3704 0044 0532 0130 01"),  # bad mod-97
    ("iban", "DE00 0000"),
    ("ip_address", "999.1.1.1"),
    ("ip_address", "version 1.2.3"),
    ("ip_address", "time 12:30"),
    ("date_of_birth", "Meeting on 2024-05-01 at noon"),  # no DOB keyword
    ("date_of_birth", "invoice dated 01.05.1980"),
    ("national_id", "000-12-3456"),  # invalid SSN area
    ("national_id", "Steuer-ID 12345678901"),  # structure rule fails
    ("national_id", "NINO BG 12 34 56 C"),  # forbidden prefix
    ("national_id", "NINO QQ 12 34 56 C"),  # Q is not a valid first letter
    ("national_id", "BSN 123456789"),  # 11-proef fails
    ("national_id", "ref 123456782"),  # valid 11-proef but no BSN keyword
    ("medical_record_number", "record of 00123456 visits"),
    ("person_name", "the patient was discharged"),
]


@pytest.mark.parametrize(("type_id", "text"), POSITIVE_CASES)
def test_builtin_type_positive(type_id: str, text: str) -> None:
    assert type_id in _types(text, type_id), f"{type_id} missed in {text!r}"


@pytest.mark.parametrize(("type_id", "text"), NEGATIVE_CASES)
def test_builtin_type_negative(type_id: str, text: str) -> None:
    assert type_id not in _types(text, type_id), f"{type_id} false positive {text!r}"


def test_every_builtin_type_has_a_positive_case() -> None:
    covered = {type_id for type_id, _ in POSITIVE_CASES}
    assert covered == set(BUILTIN_TYPE_IDS)


def test_match_spans_point_at_the_value() -> None:
    text = "Contact alice@example.com now"
    (match,) = detect(text, DetectorConfig(types=("email",)))
    assert text[match.start : match.end] == "alice@example.com"
    assert 0 < match.confidence <= 1.0


def test_national_id_locale_filter() -> None:
    text = "SSN 123-45-6789 and NINO AB 12 34 56 C"
    all_matches = detect(text, DetectorConfig(types=("national_id",)))
    assert len(all_matches) == 2
    uk_only = detect(text, DetectorConfig(types=("national_id",), locales=("uk",)))
    assert len(uk_only) == 1
    assert text[uk_only[0].start : uk_only[0].end] == "AB 12 34 56 C"


def test_overlaps_resolve_longest_first() -> None:
    text = "card 4111 1111 1111 1111"
    matches = detect(text, DetectorConfig(types=("phone", "credit_card")))
    assert [m.type for m in matches] == ["credit_card"]


def test_resolve_overlaps_prefers_confidence_on_equal_length() -> None:
    kept = resolve_overlaps(
        [Match("a", 0, 5, 0.5), Match("b", 0, 5, 0.9), Match("c", 10, 12, 1.0)]
    )
    assert [(m.type, m.start) for m in kept] == [("b", 0), ("c", 10)]


def test_default_config_scans_every_builtin_type() -> None:
    text = "alice@example.com DOB: 1980-05-01 IBAN DE89 3704 0044 0532 0130 00"
    assert set(_types(text)) == {"email", "date_of_birth", "iban"}


def test_empty_text_returns_no_matches() -> None:
    assert detect("") == []
    assert detect(None) == []  # type: ignore[arg-type]


class TestCustomPatterns:
    @pytest.mark.parametrize(
        "pattern",
        ["(a+)+", r"(\w*\s?)*", "(x{2,}){3,}", "((a)+)+", r"(?:\d{3}-)+\d{4}"],
    )
    def test_nested_quantifier_is_rejected(self, pattern: str) -> None:
        with pytest.raises(UnsafePatternError, match="nested quantifier"):
            compile_safe_regex(pattern)

    @pytest.mark.parametrize(
        "pattern",
        ["(ab)+c", "a+b+", "[a+]+", "(?:a|b)+", "(a+)b+", "(?P<x>ab)+", "(?i)abc+"],
    )
    def test_safe_patterns_compile(self, pattern: str) -> None:
        assert compile_safe_regex(pattern).pattern == pattern

    @pytest.mark.parametrize("pattern", [r"^(\d+)\1$", r"(?P<x>a)(?P=x)", r"(a)\g<1>"])
    def test_backreferences_are_rejected(self, pattern: str) -> None:
        with pytest.raises(UnsafePatternError, match="backreference"):
            compile_safe_regex(pattern)

    def test_alternation_overlap_is_interrupted_by_the_engine_timeout(self) -> None:
        """The static gate is a coarse filter; the match timeout is the guarantee."""
        cfg = DetectorConfig(
            types=("evil",), custom_patterns=(CustomPattern("evil", r"(a|aa)+$"),)
        )
        started = time.perf_counter()
        with pytest.raises(DetectorTimeoutError):
            detect("a" * 40 + "!", cfg)
        assert time.perf_counter() - started < CUSTOM_PATTERN_TIMEOUT_SECONDS + 1.0

    def test_total_budget_caps_many_slow_patterns(self, monkeypatch) -> None:
        """Per-pattern timeouts cannot add up past the per-call budget."""
        import time as time_module

        from preloop.services.sensitive_data import detectors as module

        calls: list[float] = []

        def slow(compiled, text, timeout=module.CUSTOM_PATTERN_TIMEOUT_SECONDS):
            calls.append(timeout)
            time_module.sleep(0.12)
            return []

        monkeypatch.setattr(module, "finditer_with_timeout", slow)
        monkeypatch.setattr(module, "CUSTOM_PATTERNS_TOTAL_BUDGET_SECONDS", 0.3)
        cfg = DetectorConfig(
            custom_patterns=tuple(CustomPattern(f"p{i}", "x") for i in range(10))
        )
        with pytest.raises(DetectorTimeoutError, match="total budget"):
            detect("text", cfg)
        assert 2 <= len(calls) <= 4
        assert (
            calls[-1] < module.CUSTOM_PATTERN_TIMEOUT_SECONDS
        )  # shrunk to the remainder

    def test_budget_clock_starts_at_the_first_account_pattern(
        self, monkeypatch
    ) -> None:
        """Built-in scanning time is not charged against the account budget."""
        import time as time_module

        from preloop.services.sensitive_data import detectors as module

        monkeypatch.setattr(module, "CUSTOM_PATTERNS_TOTAL_BUDGET_SECONDS", 0.3)

        def slow_email(text, config):
            time_module.sleep(0.35)
            return []

        monkeypatch.setitem(module._BUILTIN_DETECTORS, "email", slow_email)
        cfg = DetectorConfig(
            types=("email", "badge"),
            custom_patterns=(CustomPattern("badge", r"B-\d{4}"),),
        )
        (match,) = detect("badge B-1234", cfg)
        assert match.type == "badge"

    def test_mrn_identifier_pattern_is_validated_in_its_composed_form(self) -> None:
        from preloop.services.sensitive_data.detectors import compile_mrn_pattern

        # A leading inline flag is fine with the timeout engine and matches.
        matches = detect(
            "MRN: ABC and mrn: abc",
            DetectorConfig(
                types=("medical_record_number",),
                medical_record_number_pattern="(?i)abc",
            ),
        )
        assert [m.type for m in matches] == ["medical_record_number"] * 2
        with pytest.raises(UnsafePatternError):
            compile_mrn_pattern("abc(")

    def test_length_cap(self) -> None:
        with pytest.raises(UnsafePatternError, match="exceeds"):
            compile_safe_regex("a" * 513)

    def test_invalid_flag_and_regex(self) -> None:
        with pytest.raises(UnsafePatternError, match="Unknown regex flag"):
            compile_safe_regex("abc", ["z"])
        with pytest.raises(UnsafePatternError, match="Invalid regex"):
            compile_safe_regex("abc(")

    def test_valid_custom_pattern_matches_as_its_own_type(self) -> None:
        cfg = DetectorConfig(
            types=("employee_id",),
            custom_patterns=(CustomPattern("employee_id", r"EMP-\d{6}", ("i",)),),
        )
        text = "badge emp-123456 issued"
        (match,) = detect(text, cfg)
        assert match.type == "employee_id"
        assert text[match.start : match.end] == "emp-123456"

    def test_custom_pattern_is_included_in_the_default_selection(self) -> None:
        cfg = DetectorConfig(custom_patterns=(CustomPattern("badge", r"B-\d{4}"),))
        assert "badge" in _types(
            "badge B-1234", **{"custom_patterns": cfg.custom_patterns}
        )

    def test_from_mapping_builds_custom_entries(self) -> None:
        cfg = DetectorConfig.from_mapping(
            {
                "locales": ["DE"],
                "custom_patterns": [{"name": "emp", "regex": r"EMP-\d+"}],
                "keywords": [{"name": "codes", "terms": ["Phoenix"]}],
            }
        )
        assert cfg.locales == ("de",)
        assert cfg.custom_names() == ["emp", "codes"]
        assert cfg.types is None


class TestKeywords:
    def test_keywords_match_whole_words_only(self) -> None:
        cfg = DetectorConfig(
            types=("codenames",),
            keywords=(KeywordList("codenames", ("Phoenix", "secret sauce")),),
        )
        assert _types("Project Phoenix ships", "codenames", keywords=cfg.keywords) == [
            "codenames"
        ]
        assert (
            _types("phoenixes rise; secretsauce", "codenames", keywords=cfg.keywords)
            == []
        )
        assert _types(
            "the secret sauce recipe", "codenames", keywords=cfg.keywords
        ) == ["codenames"]

    def test_case_sensitivity(self) -> None:
        insensitive = compile_keyword_pattern(["Phoenix"])
        sensitive = compile_keyword_pattern(["Phoenix"], case_sensitive=True)
        assert insensitive.search("phoenix")
        assert not sensitive.search("phoenix")

    def test_punctuated_terms_still_need_token_boundaries(self) -> None:
        pattern = compile_keyword_pattern(["c++"])
        assert pattern.search("we use c++ here")
        assert not pattern.search("abc++ here")

    def test_empty_list_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one term"):
            compile_keyword_pattern(["  "])


class TestRegistry:
    def teardown_method(self) -> None:
        reset_detectors()

    def test_registered_detector_is_selectable_by_name(self) -> None:
        def fake(text: str, _config: DetectorConfig):
            index = text.find("ZZZ")
            if index >= 0:
                yield Match("fake", index, index + 3, 0.4)

        register_detector("fake", fake, label="Fake", description="test only")
        matches = detect("a ZZZ b", DetectorConfig(types=("fake",)))
        assert [m.type for m in matches] == ["fake"]
        assert "fake" in [info.id for info in list_types()]
        assert "fake" in _types("ZZZ")  # part of the default selection

    def test_registered_detector_is_a_known_type_for_rules(self) -> None:
        from preloop.services.policy.schema import PolicyDocument, SensitiveDataConfig

        register_detector("vendor_ner", lambda text, cfg: [])
        assert "vendor_ner" in SensitiveDataConfig().known_types()
        doc = PolicyDocument.model_validate(
            {
                "version": "1.0",
                "metadata": {"name": "t"},
                "model_io": [
                    {
                        "id": "r",
                        "target": "model.request",
                        "detectors": {"pii": {"types": ["vendor_ner"]}},
                        "conditions": [
                            {"expression": "pii.found == true", "action": "deny"}
                        ],
                    }
                ],
                "sensitive_data": {"detectors": {"types": ["vendor_ner", "email"]}},
            }
        )
        assert doc.sensitive_data.detectors.types == ["vendor_ner", "email"]

    def test_builtin_names_cannot_be_shadowed(self) -> None:
        with pytest.raises(ValueError, match="built-in"):
            register_detector("email", lambda text, cfg: [])

    def test_reset_drops_registered_detectors(self) -> None:
        register_detector("tmp", lambda text, cfg: [])
        reset_detectors()
        assert "tmp" not in [info.id for info in list_types()]


def test_list_types_includes_configured_custom_entries() -> None:
    cfg = DetectorConfig(
        custom_patterns=(CustomPattern("emp", r"E\d"),),
        keywords=(KeywordList("kw", ("x",)),),
    )
    ids = [info.id for info in list_types(cfg)]
    assert ids[: len(BUILTIN_TYPE_IDS)] == list(BUILTIN_TYPE_IDS)
    assert ids[-2:] == ["emp", "kw"]
    assert all(info.example for info in list_types() if info.builtin)


def _benchmark_text(size: int = 100_000) -> str:
    rng = random.Random(1121)
    words = [
        "lorem",
        "ipsum",
        "dolor",
        "sit",
        "amet",
        "2024-05-01",
        "12:30",
        "order",
        "alice@example.com",
        "+44 20 7946 0958",
        "DE89 3704 0044 0532 0130 00",
        "203.0.113.7",
        "DOB: 1980-05-01",
        "SSN 123-45-6789",
        "patient: Jane Doe",
        "MRN: 00123456",
        "x" * 30,
        "0123456789",
        "999.1.1.1",
        "4111 1111 1111 1111",
    ]
    text = " ".join(rng.choice(words) for _ in range(size // 6))
    return text[:size]


def _coverage_active() -> bool:
    """True under coverage tracing, which slows Python-level loops several-fold."""
    try:
        import coverage

        return coverage.Coverage.current() is not None
    except Exception:  # noqa: BLE001 - coverage is optional
        return False


# One email-regex scan of the benchmark text is about 1 ms on a quiet
# machine, and ``detect`` is about 35 of those scans (~38 ms). A block this
# long is preempted the same way ``detect`` is. A single scan often finishes
# inside one quiet timeslice, so the best of three stays under 4 ms while
# ``detect`` is already past 50 ms.
_BASELINE_PASSES = 32
_SAMPLE_COUNT = 7
# Quiet-machine median of detect/baseline is about 1.1. Three full scans
# land near 3.2. Load stretches both sides of the ratio together.
_RATIO_LIMIT = 2.5
# The 50 ms cap is meaningful only while a pass in this same loop is still
# in the quiet band. At 1.3 ms/pass the matched block is ~42 ms and detect
# is still under 50 ms; the old 4 ms gate was still open at the 55–80 ms
# failures.
_QUIET_PASS_S = 0.0013
_ABSOLUTE_LIMIT_S = 0.050
_BASELINE_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")


def _benchmark_config() -> DetectorConfig:
    """Config the 100 KB benchmark scans: every built-in, plus two customs.

    Returns:
        Detector configuration with one custom pattern and one keyword list.
    """
    return DetectorConfig(
        custom_patterns=(CustomPattern("emp", r"EMP-\d{6}"),),
        keywords=(KeywordList("kw", ("Project Phoenix", "lorem")),),
    )


def _timed_baseline(text: str) -> float:
    """Time ``_BASELINE_PASSES`` email-regex scans of ``text``.

    Args:
        text: Benchmark input, normally 100 KB.

    Returns:
        Elapsed seconds for the whole block.
    """
    start = time.perf_counter()
    for _ in range(_BASELINE_PASSES):
        _BASELINE_RE.findall(text)
    return time.perf_counter() - start


def _timed(text: str, cfg: DetectorConfig) -> float:
    """Time one ``detect`` call.

    Args:
        text: Input scanned by the detectors.
        cfg: Detector configuration.

    Returns:
        Elapsed seconds.
    """
    start = time.perf_counter()
    detect(text, cfg)
    return time.perf_counter() - start


def _benchmark_samples(text: str, cfg: DetectorConfig) -> list[tuple[float, float]]:
    """Interleave a regex baseline with ``detect`` so both see the same load.

    The two timers alternate which one runs first. A stall between them then
    does not always land on ``detect``.

    Args:
        text: Benchmark input.
        cfg: Detector configuration passed to ``detect``.

    Returns:
        Pairs of ``(baseline_seconds, detect_seconds)``.
    """
    _BASELINE_RE.findall(text)
    detect(text, cfg)
    samples: list[tuple[float, float]] = []
    for index in range(_SAMPLE_COUNT):
        if index % 2 == 0:
            baseline = _timed_baseline(text)
            elapsed = _timed(text, cfg)
        else:
            elapsed = _timed(text, cfg)
            baseline = _timed_baseline(text)
        samples.append((baseline, elapsed))
    return samples


def _benchmark_failure(text: str, cfg: DetectorConfig) -> str | None:
    """Return why the 100 KB benchmark failed, or None when it held.

    Judges ``detect`` against a regex baseline measured in the same loop.
    When that baseline shows a quiet machine, also requires the fastest
    ``detect`` to finish within 50 ms.

    Args:
        text: Benchmark input.
        cfg: Detector configuration passed to ``detect``.

    Returns:
        A failure message, or None when the run is within budget.
    """
    samples = _benchmark_samples(text, cfg)
    if any(baseline <= 0 for baseline, _elapsed in samples):
        return "regex baseline timer returned a non-positive duration"
    ratios = [elapsed / baseline for baseline, elapsed in samples]
    median_ratio = statistics.median(ratios)
    if median_ratio >= _RATIO_LIMIT:
        detect_ms = statistics.median(elapsed for _baseline, elapsed in samples)
        return (
            f"detect took {detect_ms * 1000:.1f} ms median, "
            f"{median_ratio:.2f}x the interleaved regex baseline "
            f"(limit {_RATIO_LIMIT:.1f}x)"
        )
    per_pass = statistics.median(baseline / _BASELINE_PASSES for baseline, _ in samples)
    if per_pass <= _QUIET_PASS_S:
        best = min(elapsed for _baseline, elapsed in samples)
        if best >= _ABSOLUTE_LIMIT_S:
            return (
                f"detect took {best * 1000:.1f} ms "
                f"(limit {_ABSOLUTE_LIMIT_S * 1000:.0f} ms) on a quiet runner"
            )
    return None


@pytest.mark.benchmark
@pytest.mark.skipif(
    os.environ.get("PRELOOP_SKIP_BENCHMARKS") == "1",
    reason="benchmarks disabled on this runner",
)
def test_benchmark_100kb_all_types_under_50ms() -> None:
    """100 KB with every built-in plus a custom pattern and a keyword list.

    The 50 ms cap is checked only when the interleaved baseline shows a
    quiet machine. On a busy runner the cap would move with the load, so
    the test compares ``detect`` with that baseline instead.
    """
    if _coverage_active():
        pytest.skip("coverage tracing active; timing is not representative")
    text = _benchmark_text()
    assert len(text) == 100_000
    failure = _benchmark_failure(text, _benchmark_config())
    assert failure is None, failure


def test_benchmark_fails_when_detect_is_three_times_slower(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``detect`` that scans three times must fail the benchmark verdict.

    Charge each real scan one baseline interval on a local clock. Three scans
    still fit under 50 ms, so only the ratio check can catch the regression.
    """
    module = sys.modules[__name__]
    original = detect
    baseline = 0.016
    scans = 0

    def slow(text: str, config: DetectorConfig | None = None) -> list[Match]:
        nonlocal scans
        for _ in range(3):
            matches = original(text, config)
            scans += 1
        return matches

    clock = SimpleNamespace(perf_counter=lambda: scans * baseline)
    monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(module, "_timed_baseline", lambda text: baseline)
    monkeypatch.setattr(module, "detect", slow)
    failure = _benchmark_failure(_benchmark_text(), _benchmark_config())
    assert scans == 3 * (1 + _SAMPLE_COUNT)
    assert failure is not None, "three-times-slower detect was accepted"
    assert "3.00x the interleaved regex baseline" in failure


@pytest.mark.parametrize(
    "text",
    [
        # Digit runs across the groups read as a phone or a card number.
        "session_id = '01a2c8c1-1234-7890-8123-54f90882e87c'",
        "id in ('5a44efb4-0000-4000-8000-000000000000')",
        "/users/00000000-0000-4000-8000-000000000000/edit",
        "user_00000000-0000-4000-8000-000000000000",
        "commit 4111111111111111aabbccddeeff00112233aabb",
        "to 0x4111111111111111aabbccddeeff00112233aabb",
        "to 0X4111111111111111AABBCCDDEEFF00112233AABB",
        "key4111111111111111aabbccddeeff00112233aabb",
        "/find?id%3Df31aeb00-4982-4407-8941-965096ee86ef%26page%3D1",
    ],
)
def test_digits_inside_an_identifier_are_not_personal_data(text: str) -> None:
    """Replacing part of an id sends a tool a call about something else."""
    assert detect(text) == []


def test_random_identifiers_are_never_changed() -> None:
    """Cover digit layouts nobody thought to list."""
    source = random.Random(20261231)
    for _ in range(5000):
        value = str(uuid.UUID(int=source.getrandbits(128), version=4))
        assert detect(f"id='{value}' or '{value.replace('-', '')}'") == [], value


def test_personal_data_next_to_an_identifier_is_still_found() -> None:
    """The id is skipped, not the text around it."""
    row = "01a2c8c1-1234-7890-8123-54f90882e87c"
    text = f"{row}, +1 415-555-2671, 4111 1111 1111 1111, {row}"
    assert [text[m.start : m.end] for m in detect(text)] == [
        "+1 415-555-2671",
        "4111 1111 1111 1111",
    ]


def test_an_identifier_stays_visible_to_other_types() -> None:
    """Some secrets are ids, so an account's own pattern must still match one."""
    row = "01a2c8c1-1234-7890-8123-54f90882e87c"
    config = DetectorConfig(
        types=("key",), custom_patterns=(CustomPattern("key", r"01a2[\w-]+"),)
    )
    assert [m.type for m in detect(f"key {row}", config)] == ["key"]


@pytest.mark.parametrize("stamp", ["1767200000", "1795176247512", "1795176247512000"])
def test_unix_timestamps_are_not_phone_or_card_numbers(stamp: str) -> None:
    """Seconds, milliseconds and microseconds since 1970, written bare."""
    assert detect(f'{{"after": {stamp}}}') == []


@pytest.mark.parametrize(
    "number", ["4155552671", "14155552671", "+491701234567", "4111111111111111"]
)
def test_bare_phone_and_card_numbers_are_still_found(number: str) -> None:
    """Only shapes no phone or bank card has are skipped."""
    assert [m.length for m in detect(f"to {number}")] == [len(number)]


@pytest.mark.parametrize(
    "label",
    ["Name", "patient name", "Customer", "Full name", "contact", "employee name"],
)
@pytest.mark.parametrize(
    "value", ["Jane Doe", "jane doe", "Jane", "Jean-Luc Picard", "Renée O'Neil"]
)
def test_label_recall(label: str, value: str) -> None:
    """Keep human labels, including lowercase and hyphenated names."""
    assert _types(f"{label}: {value}", "person_name") == ["person_name"]


@pytest.mark.parametrize(
    "value",
    ["send-email", "list_accounts", "report.v2", "lookup", "ReadRecords", "policy-2"],
)
def test_policy_identifiers(value: str) -> None:
    """Policy tool names must reach simulation unchanged."""
    text = f"tools:\n  - name: {value}\n    source: mail\n"
    assert not _types(text, "person_name")


def test_policy_document_mixed_with_person() -> None:
    """Keep labelled names alongside a full page of synthetic tool identifiers."""
    text = "tools:\n" + "".join(
        f"  - name: send_message_{i}\n    source: mail\n" for i in range(148)
    )
    text += "contact:\n  name: Jane Doe\n"
    hits = detect(text, DetectorConfig(types=("person_name",)))
    assert [text[hit.start : hit.end] for hit in hits] == ["Jane Doe"]
