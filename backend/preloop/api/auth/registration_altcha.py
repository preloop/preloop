"""Local ALTCHA proof of work for public password registration."""

import hmac
import secrets
import time
from datetime import UTC, datetime
from typing import Any

from altcha import Payload, create_challenge, verify_solution
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from preloop.config import is_placeholder_jwt_secret, settings
from preloop.models.crud import crud_rate_limit
from preloop.models.db.session import get_session_factory

TTL_SECONDS = 300


def _key(purpose: bytes) -> bytes:
    """Derive separate signing keys from the shared installation secret."""
    secret = settings.security.secret_key
    if not secret.strip() or is_placeholder_jwt_secret(secret):
        raise HTTPException(503, "Configure a unique installation signing key.")
    return hmac.digest(
        secret.encode(),
        b"preloop/signup/altcha/v1/" + purpose,
        "sha256",
    )


def issue() -> dict[str, Any]:
    """Sign one short-lived v2 challenge, storing nothing until a valid solve."""
    return create_challenge(
        algorithm="PBKDF2/SHA-256",
        cost=1500,
        counter=500 + secrets.randbelow(1000),
        expires_at=int(time.time()) + TTL_SECONDS,
        hmac_secret=_key(b"challenge"),
        hmac_key_secret=_key(b"solution"),
    ).to_dict()


def _verify(proof: str) -> Payload | None:
    """Accept only a valid server-signed solution with a bounded lifetime."""
    try:
        payload = Payload.from_base64(proof)
        expiry = payload.challenge.parameters.expires_at
        now = time.time()
        if type(expiry) is not int or not now < expiry <= now + TTL_SECONDS + 30:
            return None
        result = verify_solution(
            payload, _key(b"challenge"), hmac_key_secret=_key(b"solution")
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        return None
    return payload if result.verified else None


def require_proof(proof: str | None) -> None:
    """Atomically consume a proof across replicas even when signup later fails."""
    invalid = HTTPException(403, "Complete the registration verification again.")
    payload = _verify(proof) if proof else None
    if not payload:
        raise invalid
    params = payload.challenge.parameters
    assert params.expires_at is not None
    # A signed expiry fixes the counter window for every encoding and retry.
    # Retain spent nonces beyond expiry to tolerate clock skew across replicas.
    start = datetime.fromtimestamp(params.expires_at - TTL_SECONDS, UTC).replace(
        tzinfo=None
    )
    try:
        with get_session_factory().begin() as db:
            count = crud_rate_limit.hit(
                db,
                key=f"registration.altcha:{params.nonce}",
                window_start=start,
                window_s=2 * TTL_SECONDS,
            )
            if count != 1 or params.expires_at <= time.time():
                raise invalid
            # Also clean up when ordinary request limiting uses memory.
            crud_rate_limit.purge_expired(
                db, now=datetime.now(UTC).replace(tzinfo=None)
            )
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Registration verification unavailable.") from exc
