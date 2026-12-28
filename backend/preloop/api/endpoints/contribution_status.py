"""Private status reads and the separate installation receipt channel."""

import hashlib
import hmac
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request

from preloop.api.endpoints.contribution import DB, Owner, owned, policy
from preloop.config import settings
from preloop.models.crud import contribution
from preloop.services import contribution_run as runs, contribution_status as status
from preloop.services.contribution_adapters import configured

router = APIRouter(prefix="/contribution", tags=["Preloop agent"])


@router.get("/{request_id}")
def read_contribution(request_id: UUID, db: DB, user: Owner) -> dict[str, Any]:
    """Read the recorded receipt without contacting a publisher."""
    row, _ = owned(db, user, request_id)
    if row.status == "cancelled":
        raise HTTPException(404, runs.MISSING)
    runs.expire(db, row)
    return dict(status.project(row, user), previous=contribution.previous(db, row))


@router.post("/{request_id}/check")
def check_contribution(
    request_id: UUID, request: Request, db: DB, user: Owner
) -> dict[str, Any]:
    """Continue or reconcile an accepted operation, never create another one.

    While GitHub waits for the person's code, each check asks GitHub once.
    When the code was entered, the same check publishes and reads back.
    """
    row, _ = owned(db, user, request_id)
    if not row.confirmed_at:
        if row.result.get("refusal"):
            # The last try was refused and nothing was opened. Show why.
            return read_contribution(request_id, db, user)
        raise HTTPException(409, runs.REVIEW)
    provider = policy(request)
    runs.advance(db, request_id, provider)
    runs.authorize(db, request_id, provider)
    row, _ = owned(db, user, request_id)
    if row.status in contribution.OBSERVABLE:
        status.reconcile(db, request_id, configured(request.app))
    return read_contribution(request_id, db, user)


@router.post("/receipts")
def contribution_receipt(
    request: Request, body: status.Delivery, db: DB, signature: str = Header(default="")
) -> dict[str, bool]:
    """Authenticate a refresh signal. Read the actual evidence independently."""
    host = configured(request.app)
    key = host.receipt_key
    if (
        not isinstance(key, bytes)
        or len(key) < 32
        or hmac.compare_digest(key, settings.security.secret_key.encode())
        or not signature.isascii()
        or not hmac.compare_digest(
            hmac.new(
                key,
                b"contribution.v1\0" + body.model_dump_json().encode(),
                hashlib.sha256,
            ).hexdigest(),
            signature,
        )
    ):
        raise HTTPException(403, "Unverified receipt.")
    status.reconcile(db, body.request_id, host, body)
    return {"accepted": True}
