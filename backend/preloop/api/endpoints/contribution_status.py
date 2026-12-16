"""Private status reads and the separate installation receipt channel."""

import hashlib
import hmac
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request

from preloop.api.endpoints.contribution import DB, Owner, owned, policy
from preloop.models.crud import contribution
from preloop.services import contribution_run as runs
from preloop.services import contribution_status as status

router = APIRouter(prefix="/contribution", tags=["Preloop agent"])


@router.get("/{request_id}")
def read_contribution(request_id: UUID, db: DB, user: Owner) -> dict[str, Any]:
    """Read the recorded receipt without contacting a publisher."""
    row, _ = owned(db, user, request_id)
    if row.status == "cancelled":
        raise HTTPException(404, runs.MISSING)
    return dict(status.project(row, user), previous=contribution.previous(db, row))


@router.post("/{request_id}/check")
def check_contribution(
    request_id: UUID, request: Request, db: DB, user: Owner
) -> dict[str, Any]:
    """Reconcile an accepted operation, never create another one."""
    row, _ = owned(db, user, request_id)
    if not row.confirmed_at:
        raise HTTPException(409, runs.REVIEW)
    runs.advance(db, request_id, policy(request))
    return read_contribution(request_id, db, user)


@router.post("/receipts")
def contribution_receipt(
    request: Request, body: status.Delivery, db: DB, signature: str = Header(default="")
) -> dict[str, bool]:
    """Authenticate private delivery evidence using a distinct installation key."""
    key = getattr(request.app.state, "contribution_receipt_key", None)
    if (
        not isinstance(key, bytes)
        or len(key) < 32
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
    status.reconcile(db, body)
    return {"accepted": True}
