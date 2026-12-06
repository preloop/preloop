"""Bootstrap exchange routes for Claude organization devices (issue #2866).

``GET`` returns what ``preloop agents bootstrap`` needs to enroll;
``POST`` exchanges the device token for an inventory-only runner credential.
Both take the device token through
:func:`preloop.api.endpoints.claude_org_devices.current_device`, which
applies the token scope, the per-token rate limit and the device rules.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from preloop.api.endpoints.claude_org_devices import current_device
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.schemas.claude_org_bootstrap import (
    ClaudeOrgBootstrapExchange,
    ClaudeOrgBootstrapPolicy,
    ClaudeOrgBootstrapResult,
)
from preloop.services import claude_org_bootstrap as bootstrap

router = APIRouter(prefix="/claude-org/devices", tags=["Claude organization devices"])

_RESPONSES: dict[int | str, dict[str, str]] = {
    401: {"description": "Invalid or replaced device token"},
    403: {"description": "Refused; `detail.code` names the reason"},
    409: {"description": "`no_registrant`"},
    410: {"description": "The device is being offboarded"},
    429: {"description": "Rate limited"},
}


def _context(db: Session, device: models.ClaudeOrgDevice) -> bootstrap.BootstrapContext:
    try:
        return bootstrap.context_for(db, device)
    except bootstrap.BootstrapRefusedError as exc:
        detail: dict[str, str] = {"code": exc.code}
        if exc.status_code == 410:
            detail["action"] = "offboard"
        raise HTTPException(status_code=exc.status_code, detail=detail) from None


@router.get("/bootstrap", response_model=ClaudeOrgBootstrapPolicy, responses=_RESPONSES)
def get_bootstrap_policy(
    response: Response,
    device: models.ClaudeOrgDevice = Depends(current_device),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgBootstrapPolicy:
    """Return the salt and policy the CLI needs before the exchange."""
    ctx = _context(db, device)
    policy = bootstrap.bootstrap_policy(db, ctx)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return ClaudeOrgBootstrapPolicy(**policy)


@router.post(
    "/bootstrap", response_model=ClaudeOrgBootstrapResult, responses=_RESPONSES
)
def post_bootstrap_exchange(
    payload: ClaudeOrgBootstrapExchange,
    response: Response,
    device: models.ClaudeOrgDevice = Depends(current_device),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgBootstrapResult:
    """Exchange the device token for an inventory-only runner credential.

    Reruns reuse the same runner with a new token. When a signed-in user's
    runner already covers the workstation, no runner is created and no
    token is returned.
    """
    ctx = _context(db, device)
    try:
        result = bootstrap.exchange(db, ctx, payload)
    except bootstrap.BootstrapRefusedError as exc:
        db.rollback()
        raise HTTPException(
            status_code=exc.status_code, detail={"code": exc.code}
        ) from None
    except Exception:
        db.rollback()
        raise
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return ClaudeOrgBootstrapResult(
        runner_id=str(result.runner.id),
        runner_token=result.token,
        account_slug=result.account_slug,
    )
