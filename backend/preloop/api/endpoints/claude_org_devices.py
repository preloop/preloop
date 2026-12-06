"""Device routes for the Preloop plugin on Claude organization seats (#2864).

``POST /claude-org/devices/claim`` takes the org enrollment key (``enro_``)
the organization's managed settings carry and returns a device token
(``cod_``). Every other route here takes that device token. Neither
credential reaches any other route: see
:func:`preloop.api.auth.key_scopes.claude_org_route_allowed`.

Both credentials are checked here rather than through
``get_current_active_user`` so the scope, the device row and the rate limits
are applied in one place, before any handler runs.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import _authenticate_with_api_key, oauth2_scheme
from preloop.api.auth.key_scopes import (
    CLAUDE_ORG_DEVICE_SCOPE,
    CLAUDE_ORG_ENROLLMENT_SCOPE,
    enforce_api_key_route_scope,
)
from preloop.models import models
from preloop.models.crud import crud_api_key
from preloop.models.db.session import get_db_session
from preloop.schemas.claude_org_device import (
    ClaudeOrgDeviceClaim,
    ClaudeOrgDeviceClaimResult,
    ClaudeOrgDeviceStatus,
    ClaudeOrgDeviceStatusResult,
)
from preloop.services import claude_org_devices as devices
from preloop.services import rate_limit

router = APIRouter(prefix="/claude-org/devices", tags=["Claude organization devices"])

_REFUSALS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Invalid, inactive or replaced credential"},
    403: {"description": "Refused; `detail.code` names the reason"},
    429: {"description": "Rate limited"},
}


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _refused(exc: devices.DeviceRefusedError) -> HTTPException:
    headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code},
        headers=headers,
    )


def _authenticate(
    db: Session, request: Request, token: str, scope: str
) -> models.ApiKey:
    """Authenticate a bearer whose scopes must be exactly ``[scope]``."""
    api_key = crud_api_key.get_by_key(db, key=token)
    _authenticate_with_api_key(db, api_key)
    assert api_key is not None
    enforce_api_key_route_scope(api_key, request)
    if list(api_key.scopes or []) != [scope]:
        raise HTTPException(403, detail={"code": "api_key_scope_denied"})
    return api_key


def org_enrollment_key(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db_session),
    _ip: None = Depends(rate_limit.limit_by_ip(rate_limit.CLAUDE_ORG_CLAIM_IP)),
) -> models.ApiKey:
    """The authenticated org enrollment key of a claim request.

    Args:
        request: Current request.
        token: Bearer.
        db: Database session.
        _ip: Per-address rate limit, charged before the key lookup.

    Returns:
        The enrollment key.
    """
    api_key = _authenticate(db, request, token, CLAUDE_ORG_ENROLLMENT_SCOPE)
    rate_limit.enforce(rate_limit.CLAUDE_ORG_CLAIM_KEY, str(api_key.id))
    return api_key


def current_device(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db_session),
) -> models.ClaudeOrgDevice:
    """The device a device-token request comes from.

    Args:
        request: Current request.
        token: Bearer.
        db: Database session.

    Returns:
        The device row.

    Raises:
        HTTPException: 401 for a replaced or offboarded token, 403
            ``member_inactive``, 429 over the per-token budget.
    """
    api_key = _authenticate(db, request, token, CLAUDE_ORG_DEVICE_SCOPE)
    rate_limit.enforce(rate_limit.CLAUDE_ORG_DEVICE, str(api_key.id))
    try:
        return devices.authorize_device_token(db, api_key=api_key)
    except devices.DeviceRefusedError as exc:
        raise _refused(exc) from None


@router.post(
    "/claim",
    response_model=ClaudeOrgDeviceClaimResult,
    responses={**_REFUSALS, 409: {"description": "`device_limit`"}},
)
def claim_device(
    payload: ClaudeOrgDeviceClaim,
    request: Request,
    response: Response,
    enrollment_key: models.ApiKey = Depends(org_enrollment_key),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgDeviceClaimResult:
    """Trade the org enrollment key for a device token.

    Claiming again for the same device and OS user returns a new token and
    retires the previous one.
    """
    client_ip: Optional[str] = rate_limit.client_ip_for_rate_limit(request)
    try:
        result = devices.claim_device(
            db, enrollment_key=enrollment_key, payload=payload, client_ip=client_ip
        )
    except devices.DeviceRefusedError as exc:
        db.commit()  # keep the refusal's audit row
        raise _refused(exc) from None
    except Exception:
        db.rollback()
        raise
    db.commit()
    _no_store(response)
    return ClaudeOrgDeviceClaimResult(
        device_id=result.device.id,
        token=result.token,
        identity_state=result.device.identity_state,
        member=result.device.member_user_id is not None,
    )


@router.post(
    "/status",
    response_model=ClaudeOrgDeviceStatusResult,
    responses={
        **_REFUSALS,
        422: {"description": "`enrolled_via_exchange` or a malformed body"},
    },
)
def post_device_status(
    payload: ClaudeOrgDeviceStatus,
    device: models.ClaudeOrgDevice = Depends(current_device),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgDeviceStatusResult:
    """Report the device's bootstrap state.

    ``offboarded`` confirms an admin's offboarding or records a removal
    started on the device: the device token stops working with this
    response.
    """
    try:
        devices.record_status(
            db,
            device=device,
            state=payload.bootstrap.state,
            reason=payload.bootstrap.reason,
            cli_version=payload.bootstrap.cli_version,
        )
    except devices.DeviceRefusedError as exc:
        db.rollback()
        raise _refused(exc) from None
    db.commit()
    return ClaudeOrgDeviceStatusResult(
        bootstrap_state=device.bootstrap_state,
        bootstrap_reason=device.bootstrap_reason,
    )
