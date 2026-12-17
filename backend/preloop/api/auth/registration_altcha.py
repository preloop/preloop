"""Local ALTCHA proof of work for public password registration."""

import hmac
import secrets
import time
from datetime import UTC, datetime
from typing import Any

from altcha import Payload, create_challenge, verify_solution
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.config import is_placeholder_jwt_secret, settings
from preloop.models.crud import crud_rate_limit
from preloop.services.rate_limit import maybe_purge_postgres

TTL_SECONDS = 300
NONCE_PREFIX = "registration.altcha:"
INVALID_PROOF = "Complete the registration verification again."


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


def require_proof(db: Session, proof: str | None) -> None:
    """Atomically consume a proof across replicas even when signup later fails."""
    invalid = HTTPException(403, INVALID_PROOF)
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
        count = crud_rate_limit.hit(
            db,
            key=f"{NONCE_PREFIX}{params.nonce}",
            window_start=start,
            window_s=2 * TTL_SECONDS,
        )
        if count != 1 or params.expires_at <= time.time():
            db.rollback()
            raise invalid
        # Also clean up when ordinary request limiting uses memory.
        maybe_purge_postgres(db)
        db.commit()
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Registration verification unavailable.") from exc
