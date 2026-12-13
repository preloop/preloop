"""Signature verification for generic flow webhook deliveries (#1415).

Pure functions, no database access. The wire contract is permanent:

* ``timestamp`` scheme: header ``t=<unix seconds>,v1=<hex>``; the HMAC covers
  ``"<t>." + body``. Byte-compatible with outbound event webhook signatures.
* ``body`` scheme: header ``<hex>``, optionally prefixed with
  ``<algorithm>=``; the HMAC covers the raw body.

The signed bytes are the request body exactly as received. Nothing in this
module logs the secret, the signature or the body.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from preloop.services.event_webhooks.signing import (
    parse_signature_header,
    signed_payload,
)

DEFAULT_SIGNATURE_HEADER = "X-Preloop-Signature"
DEFAULT_SIGNATURE_ALGORITHM = "sha256"
DEFAULT_SIGNATURE_SCHEME = "timestamp"
DEFAULT_REPLAY_WINDOW_SECONDS = 300
MAX_DELIVERY_ID_LENGTH = 128

REASON_MISSING = "missing_signature"
REASON_MALFORMED = "malformed_signature"
REASON_STALE = "stale_timestamp"
REASON_BAD = "bad_signature"

_DIGESTS = {"sha256": hashlib.sha256, "sha512": hashlib.sha512}
_HEX = re.compile(r"^[0-9a-fA-F]+$")


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of verifying one delivery.

    Attributes:
        ok: True when the signature is valid and fresh.
        reason: Failure reason for the audit row; None when ``ok``.
        delivery_key: Replay key derived from signed content; None on failure.
    """

    ok: bool
    reason: Optional[str] = None
    delivery_key: Optional[str] = None


def _resolve_path(payload: Any, path: str) -> Any:
    """Resolve a dotted path; numeric segments index lists, misses are None."""
    current = payload
    for part in path.split("."):
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
        if current is None:
            return None
    return current


def derive_delivery_key(
    config: Mapping[str, Any], body: bytes, signed_bytes: bytes
) -> str:
    """Return the replay key for a verified delivery, from signed content only.

    Args:
        config: The flow's ``webhook_config``.
        body: Raw request body.
        signed_bytes: The exact bytes the HMAC covered.

    Returns:
        ``delivery:id:<value>`` when ``delivery_id_path`` resolves to a string
        or integer of at most 128 characters; otherwise
        ``delivery:sig:<40 hex>`` for the ``timestamp`` scheme and
        ``content:<32 hex>`` for the ``body`` scheme.
    """
    path = config.get("delivery_id_path")
    if isinstance(path, str) and path:
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        value = _resolve_path(payload, path)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            text = str(value)
            if 0 < len(text) <= MAX_DELIVERY_ID_LENGTH:
                return f"delivery:id:{text}"
    scheme = config.get("signature_scheme") or DEFAULT_SIGNATURE_SCHEME
    if scheme == "timestamp":
        return f"delivery:sig:{hashlib.sha256(signed_bytes).hexdigest()[:40]}"
    return f"content:{hashlib.sha256(body).hexdigest()[:32]}"


def verify_delivery(
    config: Mapping[str, Any],
    headers: Mapping[str, str],
    body: bytes,
    now: int,
) -> VerificationResult:
    """Verify the signature of one webhook delivery.

    Args:
        config: The flow's ``webhook_config`` with ``signing_secret`` set.
        headers: Request headers (case-insensitive mapping).
        body: Raw request body, before any JSON parse.
        now: Current unix time in seconds.

    Returns:
        The verification result. A wrong signature is reported as
        ``bad_signature`` even when its timestamp is also stale, so staleness
        is only ever reported for a delivery signed with the right secret.
    """
    secret = config.get("signing_secret")
    if not isinstance(secret, str) or not secret:
        return VerificationResult(False, REASON_BAD)
    header_name = config.get("signature_header") or DEFAULT_SIGNATURE_HEADER
    algorithm = config.get("signature_algorithm") or DEFAULT_SIGNATURE_ALGORITHM
    scheme = config.get("signature_scheme") or DEFAULT_SIGNATURE_SCHEME
    window = config.get("replay_window_seconds") or DEFAULT_REPLAY_WINDOW_SECONDS
    digest = _DIGESTS.get(algorithm)
    if digest is None or scheme not in ("timestamp", "body"):
        return VerificationResult(False, REASON_MALFORMED)

    raw = (headers.get(header_name) or "").strip()
    if not raw:
        return VerificationResult(False, REASON_MISSING)

    timestamp: Optional[int] = None
    if scheme == "timestamp":
        timestamp, candidates = parse_signature_header(raw)
        if timestamp is None or not candidates:
            return VerificationResult(False, REASON_MALFORMED)
        signed_bytes = signed_payload(timestamp, body)
    else:
        prefix, sep, rest = raw.partition("=")
        if sep:
            if prefix.strip().lower() != algorithm:
                return VerificationResult(False, REASON_MALFORMED)
            raw = rest.strip()
        candidates = [raw]
        signed_bytes = body

    candidates = [c.lower() for c in candidates if _HEX.match(c)]
    if not candidates:
        return VerificationResult(False, REASON_MALFORMED)

    expected = hmac.new(secret.encode("utf-8"), signed_bytes, digest).hexdigest()
    matched = False
    for candidate in candidates:
        matched = hmac.compare_digest(expected, candidate) or matched
    if not matched:
        return VerificationResult(False, REASON_BAD)
    if timestamp is not None and abs(int(now) - timestamp) > int(window):
        return VerificationResult(False, REASON_STALE)
    return VerificationResult(
        True, None, derive_delivery_key(config, body, signed_bytes)
    )
