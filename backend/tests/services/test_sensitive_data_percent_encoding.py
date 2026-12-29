"""Sensitive values in percent-encoded text are found and replaced in place.

Synthetic data only: documented test numbers and ``example.com`` addresses.
"""

from __future__ import annotations

import random
import time
from urllib.parse import quote, unquote, urlencode

import pytest

from preloop.services.sensitive_data import detectors
from preloop.services.sensitive_data.detectors import (
    CustomPattern,
    DetectorConfig,
    DetectorTimeoutError,
    KeywordList,
    detect,
)
from preloop.services.sensitive_data.redact import redact_structure, redact_text

EMAIL = "anna.test@example.com"
CARD = "4111 1111 1111 1111"
IBAN = "DE89 3704 0044 0532 0130 00"


def _redact(text: str, *types: str) -> str:
    out = redact_text(text, DetectorConfig(types=types or None))[0]
    assert out is not None
    return out


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "https://example.com/u?email=anna.test%40example.com&page=2",
            "https://example.com/u?email=[REDACTED:email]&page=2",
        ),
        (
            "https://example.com/pay?card=4111%201111%201111%201111&x=a%20b",
            "https://example.com/pay?card=[REDACTED:credit_card]&x=a%20b",
        ),
        # Lower-case escapes, and an escape on either side of the value.
        (
            "/login?next=%2fprofile%3femail%3danna.test%40example.com%26tab%3d1",
            "/login?next=%2fprofile%3femail%3d[REDACTED:email]%26tab%3d1",
        ),
        # The value itself has no escape, only its surroundings do.
        (
            "next=%2Fprofile%3Femail%3Danna.test@example.com%26tab%3D1",
            "next=%2Fprofile%3Femail%3D[REDACTED:email]%26tab%3D1",
        ),
        (
            "q=card%204111111111111111%20ok",
            "q=card%20[REDACTED:credit_card]%20ok",
        ),
        # Encoded twice, as in a redirect address inside another one.
        (
            "r=https%3A%2F%2Fexample.com%2F%3Fe%3Danna.test%2540example.com%26a%3D1",
            "r=https%3A%2F%2Fexample.com%2F%3Fe%3D[REDACTED:email]%26a%3D1",
        ),
        # Form encoding writes a space as "+".
        (
            "https://example.com/pay?card=4111+1111+1111+1111&to=J+D",
            "https://example.com/pay?card=[REDACTED:credit_card]&to=J+D",
        ),
        (
            "email=anna%2Btag%40example.com&n=1",
            "email=[REDACTED:email]&n=1",
        ),
        (
            "email=anna+tag%40example.com&n=1",
            "email=[REDACTED:email]&n=1",
        ),
        ("tel:%2B14155552671", "tel:[REDACTED:phone]"),
        ("dob%3A%201980%2D05%2D01 ok", "dob%3A%20[REDACTED:date_of_birth] ok"),
        ("DOB: 1980%2F05%2F01", "DOB: [REDACTED:date_of_birth]"),
        (
            "medical%20record: 00123456",
            "medical%20record: [REDACTED:medical_record_number]",
        ),
    ],
)
def test_encoded_values_are_replaced_and_the_rest_is_kept(
    text: str, expected: str
) -> None:
    assert _redact(text) == expected


@pytest.mark.parametrize("value,kind", [(EMAIL, "email"), (CARD, "credit_card")])
def test_plain_and_encoded_copies_in_one_text(value: str, kind: str) -> None:
    encoded = "".join(f"%{byte:02X}" for byte in value.encode())
    text = f"{value} | {quote(value)} | {urlencode({'v': value, 'w': 1})} | {encoded}"
    out, counts = redact_text(text, DetectorConfig(types=(kind,)))
    token = f"[REDACTED:{kind}]"
    assert out == f"{token} | {token} | v={token}&w=1 | {token}"
    assert counts == {kind: 4}


@pytest.mark.parametrize(
    "text",
    [
        "100% sure, 50%off, %zz %4 %",
        "https://example.com/a%20b/%C3%A9t%C3%A9?q=x%2Fy%3D1&z=%E2%82%AC",
        "https://example.com/o?id=order%2012345678&n=caf%E9%FF%C3",
        "printf('%20d %05.2f')",
        "a+b=c&d=1+2",
        "https://example.com/?ids=100%2C200%2C300",
    ],
)
def test_text_without_sensitive_values_is_untouched(text: str) -> None:
    assert _redact(text) == text


def test_multibyte_text_keeps_the_offsets_right() -> None:
    text = f"n=J%C3%BCrgen%20%E2%82%AC%F0%9F%98%80&e={quote(EMAIL)}&c=%C3%A9"
    assert _redact(text) == "n=J%C3%BCrgen%20%E2%82%AC%F0%9F%98%80&e=" + (
        "[REDACTED:email]&c=%C3%A9"
    )


def test_a_literal_percent_does_not_hide_a_value() -> None:
    """``%41`` could be an escaped A, but no encoder writes one."""
    out = _redact("rate 5%4111111111111111 end", "credit_card")
    assert "1111" not in out and "[REDACTED:credit_card]" in out


def test_spans_point_at_the_original_text() -> None:
    text = "see https://example.com/?e=anna.test%40example.com now"
    (match,) = detect(text, DetectorConfig(types=("email",)))
    assert text[match.start : match.end] == "anna.test%40example.com"
    assert unquote(text[match.start : match.end]) == EMAIL


def test_account_patterns_and_keywords_see_the_decoded_text() -> None:
    config = DetectorConfig(
        types=("ref", "codes"),
        custom_patterns=(CustomPattern("ref", r"EMP/\d{6}"),),
        keywords=(KeywordList("codes", ("Project Phoenix",)),),
    )
    out, _ = redact_text("u?a=EMP%2F123456&b=Project%20Phoenix&c=1", config)
    assert out == "u?a=[REDACTED:ref]&b=[REDACTED:codes]&c=1"


def test_windows_do_not_join_unrelated_text() -> None:
    """Text far apart in the original never forms one match."""
    gap = "lorem " * 60
    text = f"a%20b 4111 1111 {gap}1111%201111 x"
    assert _redact(text, "credit_card") == text


def test_card_match_leaves_the_following_separator() -> None:
    out = _redact(f"card {CARD} iban {IBAN}")
    assert out == "card [REDACTED:credit_card] iban [REDACTED:iban]"
    assert _redact("4111-1111-1111-1111- x") == "[REDACTED:credit_card]- x"


def test_structures_are_redacted_too() -> None:
    value = {"url": "https://example.com/?e=anna.test%40example.com", "n": 1}
    out, counts = redact_structure(value, DetectorConfig(types=("email",)))
    assert out == {"url": "https://example.com/?e=[REDACTED:email]", "n": 1}
    assert counts == {"email": 1}


def test_all_readings_share_one_account_pattern_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(detectors, "CUSTOM_PATTERNS_TOTAL_BUDGET_SECONDS", 0.2)
    monkeypatch.setattr(detectors, "CUSTOM_PATTERN_TIMEOUT_SECONDS", 10)
    config = DetectorConfig(
        types=("slow",), custom_patterns=(CustomPattern("slow", r"(a|aa)+$"),)
    )
    started = time.monotonic()
    with pytest.raises(DetectorTimeoutError):
        detect("%2541 " + "a" * 60 + "! %2541", config)
    assert time.monotonic() - started < 1.5


@pytest.mark.parametrize(
    "text",
    [
        "%41" * 60_000,
        "%25" * 60_000,
        "%D0%9F" * 30_000,
        "%" * 200_000,
        "a%20" * 50_000,
        "x=" + "a+" * 90_000 + "&",
        "?a=b+c" * 30_000,
        "=" * 200_000,
        ("word " * 40 + "a%20b ") * 900,
    ],
    ids=lambda text: repr(text[:8]),
)
def test_hostile_text_stays_linear(text: str) -> None:
    """The cost follows the length. Quadratic work here would take minutes."""
    config = DetectorConfig(types=("email", "credit_card", "iban"))
    started = time.perf_counter()
    detect(text, config)
    assert time.perf_counter() - started < 5


def test_email_detector_finds_what_the_single_pattern_finds() -> None:
    rng = random.Random(7)
    alphabet = ["a", "b.c", "@", ".", "com", "%", "-", "+", " ", "é", "_", "1", ".io"]
    for _ in range(20_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14)))
        found = [
            (m.start, m.end) for m in detectors._detect_email(text, DetectorConfig())
        ]
        assert found == [m.span() for m in detectors._EMAIL_RE.finditer(text)], text


def test_plain_text_costs_no_second_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setitem(
        detectors._BUILTIN_DETECTORS,
        "email",
        lambda text, config: seen.append(text) or [],
    )
    detect("no escapes, 100% plain + simple", DetectorConfig(types=("email",)))
    assert len(seen) == 1
    seen.clear()
    big = "plain words " * 10_000
    detect(big + "a%20b " + big, DetectorConfig(types=("email",)))
    assert len(seen) == 2 and len(seen[1]) < 1_000
