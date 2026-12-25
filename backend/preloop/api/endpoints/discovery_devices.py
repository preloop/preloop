"""Devices that report discovery, named from what the server already holds.

Discovery reports carry a salted fingerprint and no hostname. These routes
join that fingerprint to runner hostnames, onboarding hostnames and an
optional admin label, and to the people whose credentials or agents are on
the device. Viewing needs ``view_agents``; e-mail addresses are included
only for viewers who may also see the user list (``view_users``). Labelling
needs ``manage_agents``.
"""

import logging
import re
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_audit_log,
    crud_discovery_device,
    crud_discovery_observation,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.agent_discovery import HEX_SHA256_PATTERN
from preloop.schemas.discovery_device import (
    DeviceLabelUpdate,
    DiscoveryDevice,
    DiscoveryDeviceList,
)
from preloop.services.harness_inventory import viewer_is_account_admin
from preloop.services.member_scope import ensure_can_manage_device
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

logger = logging.getLogger(__name__)
router = APIRouter()

#: Most devices one list response carries, newest first.
DEVICE_LIST_LIMIT = 1000


def _visible(devices: list[dict[str, Any]], *, emails: bool) -> list[dict[str, Any]]:
    """Drop e-mail addresses the viewer may not see."""
    if emails:
        return devices
    return [
        {**d, "people": [{**p, "email": None} for p in d["people"]]} for d in devices
    ]


def _directory(
    db: Session,
    viewer: models.User,
    account_id: UUID,
    **filters: Any,
) -> tuple[list[dict[str, Any]], bool]:
    versions_visible = viewer_is_account_admin(db, viewer)
    devices = crud_discovery_device.directory(
        db,
        account_id=account_id,
        include_runner_versions=versions_visible,
        **filters,
    )
    emails = user_holds_permission(db, viewer, "view_users")
    return _visible(devices, emails=emails), versions_visible


@router.get("/agents/discovery-devices", response_model=DiscoveryDeviceList)
@require_permission("view_agents")
def list_discovery_devices(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    person_id: UUID | None = None,
    fingerprint: Annotated[
        list[str] | None,
        Query(
            max_length=DEVICE_LIST_LIMIT,
            description="Only these devices; repeat the parameter.",
        ),
    ] = None,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveryDeviceList:
    """Return reporting devices with their best name, people and agents.

    At most ``DEVICE_LIST_LIMIT`` devices, most recently seen first;
    ``truncated`` says when more exist. Pages that show a known set of
    devices pass their fingerprints instead of reading the whole account.
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    if fingerprint is not None and any(
        not re.fullmatch(HEX_SHA256_PATTERN, fp) for fp in fingerprint
    ):
        raise HTTPException(status_code=422, detail="Invalid device fingerprint")
    items, versions_visible = _directory(
        db, current_user, account.id, person_id=person_id, fingerprints=fingerprint
    )
    return DiscoveryDeviceList.model_validate(
        {
            "items": items[:DEVICE_LIST_LIMIT],
            "versions_visible": versions_visible,
            "truncated": len(items) > DEVICE_LIST_LIMIT,
        }
    )


def _device_detail(
    db: Session, account_id: UUID, item: dict[str, Any]
) -> DiscoveryDevice:
    """Attach retained Codex policies only to a device's detail response."""
    if any(agent["agent_kind"] == "codex" for agent in item["agents"]):
        item["codex_managed_policies"] = (
            crud_discovery_observation.latest_codex_policies(
                db, account_id=account_id, fingerprint=item["fingerprint"]
            )
        )
    return DiscoveryDevice.model_validate(item)


@router.get("/agents/discovery-devices/{fingerprint}", response_model=DiscoveryDevice)
@require_permission("view_agents")
def get_discovery_device(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    fingerprint: str = Path(pattern=HEX_SHA256_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveryDevice:
    """Return one reporting device; 404 when the account never saw it."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    items, _ = _directory(db, current_user, account.id, fingerprints=[fingerprint])
    if not items:
        raise HTTPException(status_code=404, detail="Device not found")
    return _device_detail(db, account.id, items[0])


@router.put(
    "/agents/discovery-devices/{fingerprint}/label", response_model=DiscoveryDevice
)
@require_permission("manage_own_agents")
def set_discovery_device_label(
    payload: DeviceLabelUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    fingerprint: str = Path(pattern=HEX_SHA256_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveryDevice:
    """Name a device for everyone on the account, or clear its name."""
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    if not crud_discovery_device.known(
        db, account_id=account.id, fingerprint=fingerprint
    ):
        raise HTTPException(status_code=404, detail="Device not found")
    ensure_can_manage_device(
        db, current_user, account_id=account.id, fingerprint=fingerprint
    )
    previous, label = crud_discovery_device.set_label(
        db,
        account_id=account.id,
        fingerprint=fingerprint,
        label=payload.label,
        user_id=current_user.id,
    )
    db.commit()
    try:
        log_config_change(
            db,
            user=current_user,
            config_type="discovery_device_label",
            action="updated",
            old_value={"fingerprint": fingerprint, "label": previous},
            new_value={"fingerprint": fingerprint, "label": label},
        )
    except Exception as exc:
        logger.warning("Device label audit row was not written: %s", type(exc).__name__)
    items, _ = _directory(db, current_user, account.id, fingerprints=[fingerprint])
    return _device_detail(db, account.id, items[0])


@router.delete("/agents/discovery-devices/{fingerprint}", status_code=204)
@require_permission("manage_agents")
def delete_discovery_device(
    request: Request,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    fingerprint: str = Path(pattern=HEX_SHA256_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Delete the device's discovery reports, inventory and fleet findings."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    # Discovery ingestion takes this same lock before updating the projections.
    crud_account.lock_for_update(db, account_id=account.id)
    counts = crud_discovery_device.delete_for_account(
        db, account_id=account.id, fingerprint=fingerprint
    )
    if not any(counts.values()):
        raise HTTPException(404, detail="Device not found")
    from preloop.models.crud import discovery_review

    discovery_review.refresh(db, account.id)
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action="configuration_change",
        resource_type="discovery_device",
        resource_id=fingerprint,
        status="success",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        details={
            "config_type": "discovery_device",
            "action": "deleted",
            "counts": counts,
        },
        commit=False,
    )
    db.commit()
