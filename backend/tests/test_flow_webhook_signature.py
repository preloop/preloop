"""Unit tests for flow webhook signature verification (#1415).

Each test states its card: protects / fails_when / no_claim.
"""

import hashlib
import hmac
import json
from typing import Any

import pytest
from pydantic import ValidationError

from preloop.models import schemas
from preloop.models.db.encrypted_types import CONFIG_SECRET_KEYS
from preloop.services.event_webhooks.signing import signature_header
from preloop.services.flow_webhook_signature import (
    VerificationResult,
    verify_delivery,
)

SECRET = "synthetic-signing-secret-of-at-least-32-chars"
BODY = json.dumps({"id": "evt_1", "data": {"n": 1}}).encode()
NOW = 1_800_000_000


def _config(**overrides: Any) -> dict[str, Any]:
    return {"signing_secret": SECRET, **overrides}


def _sig(body: bytes, algorithm: str = "sha256", prefix: bytes = b"") -> str:
    digest = getattr(hashlib, algorithm)
    return hmac.new(SECRET.encode(), prefix + body, digest).hexdigest()


def _ts_header(body: bytes, t: int = NOW, algorithm: str = "sha256") -> str:
    return f"t={t},v1={_sig(body, algorithm, str(t).encode() + b'.')}"


def _verify(config: dict[str, Any], header: str | None) -> VerificationResult:
    name = config.get("signature_header") or "X-Preloop-Signature"
    headers = {} if header is None else {name: header}
    return verify_delivery(config, headers, BODY, NOW)


@pytest.mark.parametrize("algorithm", ["sha256", "sha512"])
def test_timestamp_scheme_accepts_correct_signature(algorithm: str) -> None:
    """protects=a correct t/v1 signature verifies for both digests;
    fails_when=a valid delivery is rejected or sha512 is computed as sha256;
    no_claim=none beyond protects."""
    result = _verify(
        _config(signature_algorithm=algorithm), _ts_header(BODY, algorithm=algorithm)
    )
    assert result.ok and result.reason is None
    assert result.delivery_key and result.delivery_key.startswith("delivery:sig:")


def test_timestamp_scheme_matches_outbound_event_webhook_signature() -> None:
    """protects=byte compatibility with the outbound X-Preloop-Signature;
    fails_when=the inbound signed bytes drift from the outbound signer;
    no_claim=does not send a real event webhook."""
    header = signature_header(SECRET, BODY, NOW)
    result = _verify(_config(delivery_id_path="id"), header)
    assert result.ok
    assert result.delivery_key == "delivery:id:evt_1"


def test_timestamp_scheme_any_v1_may_match_and_unknown_parts_ignored() -> None:
    """protects=several v1 parts with one valid, plus unknown parts, verify;
    fails_when=only the first v1 is checked or v2 breaks parsing;
    no_claim=none beyond protects."""
    good = _ts_header(BODY)
    header = good.replace(",v1=", f",v2=zz,v1={'0' * 64},v1=")
    assert _verify(_config(), header).ok


@pytest.mark.parametrize(
    "make_header",
    [
        lambda: _sig(BODY),
        lambda: "sha256=" + _sig(BODY),
        lambda: _sig(BODY).upper(),
        lambda: "SHA256=" + _sig(BODY).upper(),
    ],
)
def test_body_scheme_accepts_bare_prefixed_and_uppercase(make_header: Any) -> None:
    """protects=body scheme accepts bare hex, algorithm prefix, any hex case;
    fails_when=a prefix or uppercase digest is rejected;
    no_claim=none beyond protects."""
    result = _verify(_config(signature_scheme="body"), make_header())
    assert result.ok
    assert result.delivery_key == "content:" + hashlib.sha256(BODY).hexdigest()[:32]


def test_body_scheme_sha512() -> None:
    """protects=body scheme honours sha512; fails_when=digest is ignored;
    no_claim=none beyond protects."""
    config = _config(signature_scheme="body", signature_algorithm="sha512")
    assert _verify(config, "sha512=" + _sig(BODY, "sha512")).ok
    assert _verify(config, _sig(BODY, "sha256")).reason == "bad_signature"


@pytest.mark.parametrize("header", [None, "", "   "])
def test_missing_signature(header: str | None) -> None:
    """protects=absent or empty header is missing_signature;
    fails_when=an unsigned delivery passes or gets another reason;
    no_claim=none beyond protects."""
    result = _verify(_config(), header)
    assert not result.ok and result.reason == "missing_signature"
    assert result.delivery_key is None


@pytest.mark.parametrize(
    ("scheme", "header"),
    [
        ("timestamp", "v1=" + "a" * 64),
        ("timestamp", f"t={NOW}"),
        ("timestamp", f"t={NOW},v1=not-hex"),
        ("timestamp", "a" * 64),
        ("body", "not-hex"),
        ("body", "sha1=" + "a" * 40),
        ("body", f"t={NOW},v1=" + "a" * 64),
    ],
)
def test_malformed_signature(scheme: str, header: str) -> None:
    """protects=non-hex values and a timestamp header without t or v1 are
    malformed_signature; fails_when=they pass or raise;
    no_claim=none beyond protects."""
    result = _verify(_config(signature_scheme=scheme), header)
    assert not result.ok and result.reason == "malformed_signature"


def test_bad_signature_wrong_secret_and_tampered_body() -> None:
    """protects=a wrong digest or a body changed by one byte is bad_signature;
    fails_when=either verifies; no_claim=none beyond protects."""
    assert _verify(_config(), f"t={NOW},v1={'0' * 64}").reason == "bad_signature"
    header = _ts_header(BODY)
    tampered = verify_delivery(
        _config(), {"X-Preloop-Signature": header}, BODY + b" ", NOW
    )
    assert not tampered.ok and tampered.reason == "bad_signature"
    body_scheme = verify_delivery(
        _config(signature_scheme="body"),
        {"X-Preloop-Signature": _sig(BODY)},
        BODY[:-1] + b"]",
        NOW,
    )
    assert body_scheme.reason == "bad_signature"


@pytest.mark.parametrize(
    ("offset", "ok"), [(300, True), (-300, True), (301, False), (-301, False)]
)
def test_timestamp_window_edges(offset: int, ok: bool) -> None:
    """protects=t exactly at the window bound passes, one second past is
    stale_timestamp in both directions; fails_when=the bound is off by one or
    future timestamps are unbounded; no_claim=uses an injected clock."""
    result = _verify(_config(), _ts_header(BODY, t=NOW - offset))
    assert result.ok is ok
    assert result.reason == (None if ok else "stale_timestamp")


def test_custom_window_and_stale_only_for_correct_signature() -> None:
    """protects=replay_window_seconds is honoured and a wrong signature with a
    stale t reports bad_signature; fails_when=the default 300 is always used or
    staleness is reported without the secret; no_claim=none beyond protects."""
    config = _config(replay_window_seconds=60)
    assert _verify(config, _ts_header(BODY, t=NOW - 61)).reason == "stale_timestamp"
    assert _verify(config, _ts_header(BODY, t=NOW - 60)).ok
    stale_wrong = f"t={NOW - 9999},v1={'0' * 64}"
    assert _verify(config, stale_wrong).reason == "bad_signature"


def test_custom_header_name_is_case_insensitive_with_real_headers() -> None:
    """protects=the configured header name is the one read;
    fails_when=the default header is read instead;
    no_claim=starlette Headers stands in for a live request."""
    from starlette.datastructures import Headers

    config = _config(signature_header="X-Hub-Signature-256", signature_scheme="body")
    headers = Headers({"x-hub-signature-256": "sha256=" + _sig(BODY)})
    assert verify_delivery(config, headers, BODY, NOW).ok
    wrong = Headers({"X-Preloop-Signature": "sha256=" + _sig(BODY)})
    assert verify_delivery(config, wrong, BODY, NOW).reason == "missing_signature"


def test_delivery_key_derivation() -> None:
    """protects=the three delivery key shapes and the id bounds;
    fails_when=a key is read from unsigned content, an over-long or non-scalar
    id is used, or two timestamps share a sig key; no_claim=none."""
    by_id = _verify(_config(signature_scheme="body", delivery_id_path="id"), _sig(BODY))
    assert by_id.delivery_key == "delivery:id:evt_1"

    missing = _config(signature_scheme="body", delivery_id_path="data.missing")
    assert (_verify(missing, _sig(BODY)).delivery_key or "").startswith("content:")
    nonscalar = _config(signature_scheme="body", delivery_id_path="data")
    assert (_verify(nonscalar, _sig(BODY)).delivery_key or "").startswith("content:")

    long_body = json.dumps({"id": "x" * 129}).encode()
    long_result = verify_delivery(
        _config(delivery_id_path="id"),
        {"X-Preloop-Signature": _ts_header(long_body)},
        long_body,
        NOW,
    )
    assert (long_result.delivery_key or "").startswith("delivery:sig:")

    first = _verify(_config(), _ts_header(BODY, t=NOW))
    second = _verify(_config(), _ts_header(BODY, t=NOW - 1))
    assert first.delivery_key != second.delivery_key
    assert len((first.delivery_key or "").removeprefix("delivery:sig:")) == 40


def test_integer_delivery_id() -> None:
    """protects=an integer id becomes a delivery:id key, a boolean does not;
    fails_when=True is used as id 'True'; no_claim=none beyond protects."""
    for value, expected in ((42, "delivery:id:42"), (True, None)):
        body = json.dumps({"id": value}).encode()
        result = verify_delivery(
            _config(signature_scheme="body", delivery_id_path="id"),
            {"X-Preloop-Signature": _sig(body)},
            body,
            NOW,
        )
        assert result.ok
        if expected:
            assert result.delivery_key == expected
        else:
            assert (result.delivery_key or "").startswith("content:")


# --- WebhookConfig validation, redaction and sealing -----------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"signature_header": "X Bad Header"},
        {"signature_header": "x" * 65},
        {"signature_algorithm": "sha1"},
        {"signature_scheme": "standard"},
        {"replay_window_seconds": 29},
        {"replay_window_seconds": 86401},
        {"signing_secret": "short"},
        {"signing_secret": "x" * 513},
        {"delivery_id_path": "a" * 257},
        {"inputs": {"Bad-Name": {"path": "a"}}},
        {"inputs": {f"n{i}": {"path": "a"} for i in range(33)}},
        {"inputs": {"ok": {"path": "a" * 257}}},
        {"inputs": {"ok": {"path": "a", "default": "d" * 1025}}},
    ],
)
def test_webhook_config_bounds_rejected(bad: dict[str, Any]) -> None:
    """protects=the spec's bounds on each new key; fails_when=an out-of-range
    value is stored; no_claim=none beyond protects."""
    with pytest.raises(ValidationError):
        schemas.WebhookConfig(**bad)


def test_webhook_config_defaults_and_bounds_accepted() -> None:
    """protects=defaults (X-Preloop-Signature, sha256, timestamp, 300, no
    inputs, pass_payload true) and the inclusive bounds; fails_when=a default
    changes silently; no_claim=none beyond protects."""
    config = schemas.WebhookConfig()
    assert config.signing_secret is None
    assert config.signature_header == "X-Preloop-Signature"
    assert config.signature_algorithm == "sha256"
    assert config.signature_scheme == "timestamp"
    assert config.replay_window_seconds == 300
    assert config.delivery_id_path is None
    assert config.inputs == {} and config.pass_payload is True
    schemas.WebhookConfig(replay_window_seconds=30)
    schemas.WebhookConfig(replay_window_seconds=86400)
    schemas.WebhookConfig(
        inputs={f"n{i}": {"path": "a.b", "default": None} for i in range(32)}
    )


def test_signing_secret_is_sealed_and_redacted() -> None:
    """protects=signing_secret is a sealed config key, is hidden from repr and
    is covered by log redaction; fails_when=the key is stored or logged in
    clear; no_claim=does not exercise the database column type."""
    from preloop.utils.redaction import redact_dict

    assert "signing_secret" in CONFIG_SECRET_KEYS
    assert SECRET not in repr(schemas.WebhookConfig(signing_secret=SECRET))
    redacted = redact_dict({"webhook_config": {"signing_secret": SECRET}})
    assert SECRET not in json.dumps(redacted)
