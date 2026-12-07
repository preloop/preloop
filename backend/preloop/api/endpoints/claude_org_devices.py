"""Device routes for the Preloop plugin on Claude organization seats (#2864).

``POST /claude-org/devices/claim`` takes the org enrollment key (``enro_``)
the organization's managed settings carry and returns a device token
(``cod_``). ``POST /claude-org/devices/plugin-missing`` also takes the
enrollment key: a seat whose plugin could not run never claimed a device
token. Every other route here takes the device token. Neither
credential reaches any other route: see
:func:`preloop.api.auth.key_scopes.claude_org_route_allowed`.

Both credentials are checked here rather than through
``get_current_active_user`` so the scope, the device row and the rate limits
are applied in one place, before any handler runs.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.types import Message

from preloop.api.auth.jwt import _authenticate_with_api_key, oauth2_scheme
from preloop.api.auth.key_scopes import (
    CLAUDE_ORG_DEVICE_SCOPE,
    CLAUDE_ORG_ENROLLMENT_SCOPE,
    enforce_api_key_route_scope,
)
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_claude_org_connection,
    crud_claude_org_plugin_install,
    crud_user,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.claude_org_device import (
    ClaudeOrgPluginMissing,
    ClaudeOrgDeviceClaim,
    CliManifest,
    ClaudeOrgDeviceClaimResult,
    ClaudeOrgDeviceStatus,
    ClaudeOrgDeviceStatusResult,
    DecisionSetJson,
    PluginReport,
    PluginReportResult,
)
from preloop.services import claude_org_devices as devices
from preloop.services import cli_manifest
from preloop.services import claude_org_plugin_report as plugin_report
from preloop.services import extension_decision_set, rate_limit

#: Largest report body accepted (the plugin lists at most 200 extensions).
MAX_REPORT_BYTES = 256 * 1024


class _BoundedPluginReportRoute(APIRoute):
    """Cap bytes supplied to FastAPI's body parser, including streamed bodies."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Return the report handler with a bounded ASGI receive stream."""
        handle = super().get_route_handler()

        async def bounded_handler(request: Request) -> Response:
            length = request.headers.get("content-length")
            if length is not None:
                significant = length.lstrip("0") or "0"
                if (
                    not length.isascii()
                    or not length.isdecimal()
                    or len(significant) > len(str(MAX_REPORT_BYTES))
                    or int(significant) > MAX_REPORT_BYTES
                ):
                    raise HTTPException(413, detail={"code": "report_too_large"})

            received = 0

            async def receive() -> Message:
                nonlocal received
                message = await request.receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > MAX_REPORT_BYTES:
                        raise HTTPException(413, detail={"code": "report_too_large"})
                return message

            return await handle(Request(request.scope, receive))

        return bounded_handler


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


def plugin_missing_key(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db_session),
    _ip: None = Depends(
        rate_limit.limit_by_ip(rate_limit.CLAUDE_ORG_PLUGIN_MISSING_IP)
    ),
) -> models.ApiKey:
    """The authenticated org enrollment key of a plugin-missing report.

    Charged to its own budgets, not the claim's, so a fleet of seats that
    cannot run the plugin never starves the claims of the seats that can.

    Args:
        request: The incoming request.
        token: Bearer token.
        db: Database session.
        _ip: Per-address rate limit.

    Returns:
        The enrollment key.
    """
    api_key = _authenticate(db, request, token, CLAUDE_ORG_ENROLLMENT_SCOPE)
    rate_limit.enforce(rate_limit.CLAUDE_ORG_PLUGIN_MISSING_KEY, str(api_key.id))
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
        return devices.authorize_device_token(
            db, api_key=api_key, for_update=request.method == "POST"
        )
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
    if result.device.member_user_id is None and result.device.seat_email:
        from preloop.services.claude_seat_invitations import maybe_invite

        maybe_invite(db, _connection(db, result.device), result.device.seat_email)
    _no_store(response)
    return ClaudeOrgDeviceClaimResult(
        device_id=result.device.id,
        token=result.token,
        identity_state=result.device.identity_state,
        member=result.device.member_user_id is not None,
    )


@router.post(
    "/plugin-missing",
    status_code=204,
    responses={
        **_REFUSALS,
        403: {"description": "`org_mismatch` or `discovery_disabled`"},
    },
)
def post_plugin_missing(
    payload: ClaudeOrgPluginMissing,
    enrollment_key: models.ApiKey = Depends(plugin_missing_key),
    db: Session = Depends(get_db_session),
) -> Response:
    """Record a seat whose plugin scripts were missing at session start.

    The composed block's own hooks send this when Claude Code could not
    install the plugin (a read-only plugins directory) or had not yet (a
    fresh container's first session), so the admin sees the seats that are
    not governed. Authenticated with the org enrollment key because such a
    seat never claimed a device token.
    """
    context = enrollment_key.context_data or {}
    connection_id = context.get(devices.CONNECTION_CONTEXT)
    if str(payload.org) != str(connection_id):
        raise HTTPException(403, detail={"code": "org_mismatch"})
    connection = crud_claude_org_connection.get_in_account(
        db, connection_id=connection_id, account_id=enrollment_key.account_id
    )
    if connection is None or not connection.enabled:
        raise HTTPException(403, detail={"code": "discovery_disabled"})
    crud_claude_org_plugin_install.record(
        db,
        account_id=connection.account_id,
        connection_id=connection.id,
        host_ref=payload.host_ref or "unknown",
        reason=payload.reason,
        claude_code_version=payload.claude_code_version,
        now=datetime.now(timezone.utc),
    )
    db.commit()
    return Response(status_code=204)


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
    connection = crud_claude_org_connection.get(db, id=device.connection_id)
    if (
        payload.bootstrap.state == "opted_out"
        and connection is not None
        and not connection.allow_device_opt_out
    ):
        raise HTTPException(403, detail={"code": "opt_out_disallowed"})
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


def _connection(
    db: Session, device: models.ClaudeOrgDevice
) -> models.ClaudeOrgConnection:
    connection = crud_claude_org_connection.get(db, id=device.connection_id)
    if connection is None:  # cascades delete the device with it
        raise HTTPException(401, detail={"code": "invalid_token"})
    return connection


def _reporter(db: Session, device: models.ClaudeOrgDevice) -> models.User:
    """The device token's owner, as ``record_discovery_report`` expects it."""
    api_key = crud_api_key.get(db, id=device.api_key_id)
    user = crud_user.get(db, id=api_key.user_id) if api_key is not None else None
    if user is None:
        raise HTTPException(401, detail={"code": "invalid_token"})
    user._auth_api_key = api_key  # type: ignore[attr-defined]
    return user


def post_plugin_report(
    payload: PluginReport,
    request: Request,
    device: models.ClaudeOrgDevice = Depends(current_device),
    db: Session = Depends(get_db_session),
) -> PluginReportResult:
    """Store the plugin's extension listing and return policy and decisions.

    Nothing is stored when discovery is off for the connection or the
    account, or when the device's CLI layer (a runner) is the reporter of
    record; the response still carries policy.
    """
    from preloop.api.endpoints.agent_discovery import record_discovery_report

    connection = _connection(db, device)
    account = crud_account.get(db, id=device.account_id)
    discovery = plugin_report.discovery_on(connection, account)
    now = datetime.now(timezone.utc)
    first_report = device.last_report_at is None
    if discovery:
        from preloop.models.crud import crud_expected_device

        token_id = device.api_key_id
        crud_expected_device.lock_account(db, account_id=device.account_id)
        db.refresh(device)
        if device.api_key_id != token_id:
            raise HTTPException(401, detail={"code": "invalid_token"})
        if device.identity_state == "rejected":
            raise HTTPException(403, detail={"code": "rejected"})
        plugin_report.touch_from_report(db, device=device, report=payload, now=now)
        if device.runner_id is None:
            try:
                request_body = plugin_report.to_discovery_request(device, payload, now)
            except ValidationError as exc:
                db.rollback()
                raise HTTPException(
                    422,
                    detail={
                        "code": "report_unmappable",
                        "errors": exc.errors(
                            include_url=False,
                            include_input=False,
                            include_context=False,
                        ),
                    },
                ) from None
            record_discovery_report(
                db,
                request_body,
                account,
                _reporter(db, device),
                source_ref=device.id,
                reported_by_user_id=device.member_user_id,
                org_device=device,
            )
        else:
            db.commit()
        if (
            connection.auto_invite
            and device.member_user_id is None
            and device.seat_email
        ):
            from preloop.services.claude_seat_invitations import maybe_invite

            maybe_invite(db, connection, device.seat_email)
    result = plugin_report.respond(
        db,
        connection=connection,
        device=device,
        discovery=discovery,
        first_report=first_report,
        seat_rev=payload.rev,
        base_url=_public_base_url(request),
        now=now,
    )
    return result


router.add_api_route(
    "/report",
    post_plugin_report,
    methods=["POST"],
    response_model=PluginReportResult,
    responses={
        **_REFUSALS,
        413: {"description": "Body over 256 KiB"},
        422: {"description": "Malformed report"},
    },
    route_class_override=_BoundedPluginReportRoute,
)


def _public_base_url(request: Request) -> str:
    """The instance URL devices and console links use."""
    return ((settings.preloop_url or "").strip() or str(request.base_url)).rstrip("/")


@router.get(
    "/decisions",
    response_model=DecisionSetJson,
    responses={
        **_REFUSALS,
        200: {
            "content": {"text/tab-separated-values": {}},
            "description": "Decision set; JSON or tab-separated by Accept",
        },
        304: {"description": "If-None-Match matched the current revision"},
    },
)
def get_decisions(
    request: Request,
    device: models.ClaudeOrgDevice = Depends(current_device),
    db: Session = Depends(get_db_session),
    accept: Optional[str] = Header(default=None),
    if_none_match: Optional[str] = Header(default=None),
) -> Response:
    """The device's decision set; ``ETag`` is its revision.

    ``Accept: text/tab-separated-values`` gives the shell layer's form,
    anything else the JSON form with pins.
    """
    connection = _connection(db, device)
    account = crud_account.get(db, id=device.account_id)
    decisions = extension_decision_set.build(
        db,
        device=device,
        org_name=connection.name,
        discovery=plugin_report.discovery_on(connection, account),
        base_url=_public_base_url(request),
    )
    etag = f'"{decisions.revision}"'
    if device.decision_revision != decisions.revision:
        device.decision_revision = decisions.revision
        db.add(device)
        db.commit()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if if_none_match and etag in [t.strip() for t in if_none_match.split(",")]:
        return Response(status_code=304, headers=headers)
    if accept and "text/tab-separated-values" in accept:
        return PlainTextResponse(
            extension_decision_set.render_tsv(decisions),
            media_type="text/tab-separated-values",
            headers=headers,
        )
    return JSONResponse(extension_decision_set.render_json(decisions), headers=headers)


@router.get(
    "/cli-manifest",
    response_model=CliManifest,
    responses={**_REFUSALS, 404: {"description": "This build pins no CLI release"}},
)
def get_cli_manifest(
    device: models.ClaudeOrgDevice = Depends(current_device),
) -> Response:
    """The CLI release this instance pins, with the SHA-256 of every asset.

    The plugin's bootstrap starter and the inventory-only runner download
    only an asset whose hash matches this manifest (#2867).
    """
    manifest = cli_manifest.load()
    if manifest is None:
        raise HTTPException(404, detail={"code": "no_manifest"})
    return JSONResponse(manifest, headers={"Cache-Control": "no-cache"})
